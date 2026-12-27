# Architecture and status

> This document records successive development snapshots. Statements about the organizer format being unknown and capabilities not yet implemented describe earlier revisions; consult the current source and release-readiness record for present status.

## Current deployment overview

```mermaid
flowchart LR
  Browser[Browser and Genie UI] -->|HTTPS / SSE| Proxy[Nginx TLS and request limits]
  Client[Official MCP client] -->|HTTPS /mcp| Proxy
  Proxy --> App[FastAPI and MCP SDK]
  App --> DB[(Persistent SQLite)]
  App -->|bounded inference| Groq[Groq API]
```

The deployed service uses a single Lightsail instance, a private persistent
SQLite database and a loopback application listener behind the HTTPS proxy.
SQLite permits a compact persistent deployment but serializes writers; this
topology is not horizontally scalable. The catalog is imported privately and
is not a live merchant feed. Backups and staged releases are described in
[the deployment guide](docs/DEPLOYMENT.md).

```mermaid
sequenceDiagram
  actor Customer
  participant UI as Genie
  participant API as Commerce / MCP
  participant DB as SQLite
  Customer->>UI: Review cart and request checkout
  UI->>API: Preview authenticated cart
  API->>DB: Bind confirmation to owner and cart snapshot
  API-->>UI: Confirmation and total
  Customer->>UI: Explicit approval (and additional approval above ₹2,000)
  UI->>API: Place with confirmation
  API->>DB: Revalidate, consume confirmation and persist order atomically
```

The backend verifies identity, cart state, expiry, dietary requirements and
budget rather than trusting model text. Unknown placement outcomes require
reconciliation instead of a blind retry. The integrated candidate permits
provisional provider text with token limits enabled; controlled tests verify
durable reported and unknown usage, and one isolated staged Groq turn recorded
reported usage after progressive text.
Tool activity and tracking have separate streaming paths. Full external
integrated-release acceptance remains pending.

### Data and trust boundaries

```mermaid
erDiagram
  USER ||--o| ACCOUNT : has
  USER ||--o{ TOKEN : authenticates
  USER ||--o{ CART_ITEM : owns
  USER ||--o{ CONFIRMATION : previews
  USER ||--o{ ORDER : places
  USER ||--o{ GROUP_MEMBER : joins
  COLLABORATIVE_GROUP ||--o{ GROUP_MEMBER : includes
  COLLABORATIVE_GROUP ||--o{ GROUP_INVITE : issues
  GROUP_MEMBER ||--o{ GROUP_SELECTION : chooses
```

This is a conceptual view; the schema uses versioned tables and additional
records for restrictions, allocation, consent, operation journals and recovery.
Tokens and invitation secrets are stored as hashes. Catalog content and model
responses are untrusted. Authenticated server code scopes user data, validates
cart changes and enforces confirmation ownership and freshness. Merchant text
does not confer tool authority. The model is not offered a checkout tool by the
Genie chat workflow.

### Intent assurance and decision evidence

```mermaid
flowchart LR
  R[Account and current requirements] --> G[Intent Assurance Graph]
  C[Catalog facts and cart version] --> G
  S[Meal and group selections] --> G
  G --> P[Bounded repair or allocation proposal]
  P --> V[Independent consistency checks]
  V --> Review[Customer review and consent]
  Review --> Checkout[Backend checkout revalidation]
```

The graph reconstructs dependencies among account policy, requirements, basket
budgets, selections and active decisions. It helps describe which evidence is
affected by a change; it is not an authorization token or a replacement for
conservative invalidation. The independent verifiers check proposals against
current facts, and decision receipts record scoped evidence. Bounded searches
can be incomplete, so a proposed repair is not proof that no other solution
exists. Missing or stale facts require clarification, recomputation or refusal.

### Ask, act and recover

The application can ask for clarification when a request lacks the information
needed for a safe action; a proposed cart change is checked against current
catalog and order constraints. The backend remains authoritative even when a
model proposes an action. Group ordering maintains participant selections and
consent separately from host checkout. Repairs and allocation operate against
bounded candidates and state-bound reviews; they do not establish that every
possible alternative was examined. See the later implementation notes for the
scope of individual mechanisms.

Current request constraints override saved preferences. The application can
use authorized previous preferences, typed multilingual input and optional
consented local-time or weather context. Weather is provider-sourced and
time-limited, not a safety or delivery fact. Optional speech uses a configured
transcription provider and editable text; physical-device and broad multilingual
accuracy are not established by mocked tests.

Versioned carts and durable journals support reconciliation after interruption.
The server must not blindly retry a potentially committed placement. The
simulator derives tracking progress from persisted order state and time, not
from a real delivery feed. Production uses one application worker: SQLite
keeps deployment and recovery manageable but serializes writes, and admission
limits are per process rather than a distributed quota. V64 intent assurance
and decision-evidence changes are present in the integrated candidate; final
deployment acceptance is still pending.

## Historical implementation notes

The sections below document successive implementation checkpoints. Where a
historical deployment or feature-status statement conflicts with the current
overview above, it describes the earlier checkpoint only.

`POST /api/eval/token` creates a fresh SQLite user and stores only a SHA-256 digest of a random bearer token. The FastAPI app hosts the official MCP SDK Streamable HTTP endpoint at `/mcp`. Request-scoped ASGI authentication resolves each token to its user; tool callers cannot supply a user ID. Stateless transport avoids carrying identity between requests. SDK localhost host and Origin checks remain enabled. Eval token issuance has no rate limit, expiry, revocation or production authentication; this service is for loopback development only.

The synthetic fixture is copied once into a SQLite development catalog. Search and menu read that catalog, and checkout reads the profile, catalog, cart and constraints in a SQLite transaction. There is no live merchant feed. The organizer format remains unknown; a future adapter must audit nulls, diet/allergen semantics, hours and location before importing. Unknown allergen metadata is not treated as an empty list, and menu labels cannot rule out cross-contact.

Cart, request constraints, version, confirmation and orders persist in SQLite. Mutations validate a proposed cart before changing it. `BEGIN IMMEDIATE` serializes SQLite writers; confirmation rows contain a digest of the secret, user ID, expiry and canonical snapshot. Preview captures current profile restrictions and address, cart version, item policy metadata and prices. Placement re-reads the relevant state and rechecks policy, budget, availability and open status. It creates an immutable order snapshot, consumes the confirmation, and clears the cart in one transaction. The order table has a unique confirmation constraint. Multiple previews can coexist but later changes invalidate their state. A consumed ID returns the existing order ID to its owner on retry.

Manual UI cart requests always include the observed cart version and a
non-authorizing account/database scope. Before sending, the browser writes an
opaque pending marker to same-origin local storage. An interrupted response
pauses UI mutations. The owner's authenticated `POST /api/genie/cart/settle`
checks that scope and invokes the optional MCP `add_to_cart` operation `fence`.
The SQLite transaction advances the cart version without changing items or
constraints, even if the cart is already invalid. A versioned edit serialized
before the fence may be reflected in the returned snapshot; one arriving later
with the old version is rejected. The snapshot cannot attribute a change to an
individual request. The model is blocked from invoking the fence. This is not a
per-operation journal, does not fence unversioned external edits, and depends
on the same SQLite database and locking used by Genie and MCP. Migration 008
stores a database identifier for the non-authorizing browser scope; it retains
no cart-operation payload. Markers are local to that browser origin, and
temporary sessions cannot be reauthenticated after they are lost.

Tests with two separate SQLite connections concurrently placing the same confirmation observed one order and one retry. This establishes only the tested at-most-one persisted order property, not exactly-once message delivery or PostgreSQL correctness. PostgreSQL is not implemented or validated; no server responded locally. Versioned additive SQL files cover accounts and delivery points. Earlier SQLite commerce tables retain their existing bootstrap. See docs/DEPLOYMENT.md for rehearsal.

Above ₹2,000 in modelled item total, placement requires an exact-total acknowledgement tied to the current preview and user. This is a caller assertion, not evidence of a human decision. Genie separately renders the preview and requires explicit approval, then a distinct high-value approval when applicable. Fees and taxes are unmodelled. With explicit coordinates and preparation times, ETA uses the longest preparation time plus great-circle travel at 20 km/h, rounded up. No actual payment, restaurant or delivery integration exists.

Simulated order progression is derived from the persisted placement timestamp in 60-second steps: PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED. Cancellation is permitted only while PLACED and uses a write transaction; the persisted cancellation timestamp determines the later timeline. These are simulated states, not real delivery events.

The HTTP suite uses a real SDK client and server for token, tool discovery and checkout; other transaction tests exercise SQLite with separate connections. The connected Genie UI and scripted development provider are implemented. The operator reported live Groq synthetic two-turn, allergy-conflict conversation, swap and ambiguity observations; they do not establish general model behavior. Headless Chrome exercised desktop and mobile demo checkout. Official data and evals, PostgreSQL and deployment are not complete. The earlier `backend/dev_api.py` remains a historical standalone spike; `backend.app:app` is the normal entry point.

## Genie request flow

A development session keeps the eval bearer token and approval state in server memory, keyed by an opaque HttpOnly SameSite cookie. Browser mutation endpoints require a custom request header and reject mismatched Origin headers. This is a local development mechanism, not production authentication. Process restarts discard sessions and pending approvals; multiple application workers do not share sessions. Before placement the app persists a 24-hour recovery capability: only a hash of the random browser session cookie, authenticated user ID and hash of the confirmation are stored. The capability permits an owner-scoped read-only order lookup after restart; it cannot restore a session, approve, cancel or place. It requires the same cookie and SQLite database. The app verifies that its database contains both the authenticated token hash and user-owned confirmation before attempting placement, and fails closed if MCP uses a different database.

Every Genie operation opens the official MCP SDK client over Streamable HTTP with the session's bearer token. Chat exposes only search, menu, cart read and cart update tools to the provider; tool invocation has a separate allowlist, and checkout is absent. A preview and the confirmation ID remain server-side. The UI sends an ordinary approval stage, followed by a different high-value stage when required. Duplicate ordinary requests cannot become the second stage. Session locking serializes actions, and backend confirmation checks remain authoritative. A network failure or cancellation during placement leaves the session in PLACEMENT_UNKNOWN, retaining the confirmation in server memory. Cart, chat and new preview actions are blocked. A user-initiated read-only track_order lookup by confirmation resolves an existing order; a missing result remains unknown because an in-flight placement might still commit. No retrying placement occurs. If the browser loses a successful response, the same recovery action can retrieve the already recorded order.

SSE streams structured tool activity and assistant text; OpenAI text is chunked after each provider response, not token-streamed. The `demo` provider is a limited deterministic script. The OpenAI Responses provider has bounded turns and tool timeouts and excludes bearer tokens and confirmation IDs from model inputs. Its prompt and basic application guards are not proof against prompt injection or incorrect extraction of request-specific constraints. It has not been verified with a working model credential. Installed sandboxed headless Chrome verified the demo flow independently of the unavailable interactive host.

With `TWIGGY_PROVIDER=groq`, Genie sends Chat Completions requests to Groq's
HTTPS endpoint using only `GROQ_API_KEY` and the configured `GROQ_MODEL`.
It sends the schemas for the four allowed MCP tools and returns sanitized
results as `tool` messages matched by `tool_call_id`. The provider receives
chat text and sanitized tool results. The MCP credential, profile address,
and preview confirmation stay server-side. The adapter handles malformed
responses, authentication failure, timeouts and quota errors without
forwarding upstream bodies. It caps each turn at four requested tools and five
provider calls, limits each completion to 1,024 tokens, and disables
parallel tool requests and HTTP redirects. Each provider request has a
20-second wall-clock deadline. A repeated tool-call ID stops the turn before
the repeated batch executes. A 401 disables Groq requests for the lifetime of
the process. The configured provider is the only provider contacted.

Groq and OpenAI Responses share the checks for model-requested tool execution,
constraint preservation and repeated cart edits, including retries that only
add explicit defaults or change the expected cart version. An unconfirmed MCP
cart write stops the model turn; the chat handler then attempts a read-only cart
refresh. A confirmed write remains in the cart if a later provider request
fails. Chat cannot invoke `place_order`. The browser binds both approval and
decline to the displayed review ID so a stale tab cannot decline a newer
preview.
Groq text is sent in post-response SSE chunks. Available prompt and completion
usage is reported with the turn's MCP call count. Mocked response tests include
a real local MCP cart edit and rejected swap. An operator reported a live two-turn Groq flow on synthetic data. Its event trace did not independently capture HTTP requests, and the model ID and account cost were not reported.

Model-initiated cart edits cannot reset request constraints: existing request allergens are merged and an existing hard budget or ETA limit cannot be raised by the model. Search and menu results supplied to Genie are filtered against persisted request constraints as well as profile policy. Menu results include a calculated ETA when the necessary location and preparation data is available. These protections do not guarantee reliable extraction of new natural-language restrictions; the real provider remains unverified. A mocked adversarial model test requests placement after reading hostile merchant text, and the application allowlist rejects the request. This is a focused test, not proof of complete prompt-injection resistance.

The dataset inspector reports structural counts, types and null/missing/blank information without record values; it is not an importer. The evaluation adapter interface does not encode the unknown organizer schema or fabricate results. ETA remains unknown when either coordinate pair or preparation data is missing or invalid. A hard ETA constraint rejects unknown or late estimates.

Genie recommendation receipts reflect the server-side eligibility filter and distinguish unknown allergen data from an explicitly supplied list. A zero-match response does not relax restrictions. Recovery lookups open the existing SQLite file read-only and return unavailable for missing or invalid databases; saving recovery state opens an existing database in read/write mode and fails before placement if it cannot verify ownership. The intake checklist is in `docs/ORGANIZER_DATA.md`.

Account identities have a dedicated username and password verifier. Eval users have neither. The application holds a short-lived account MCP credential in memory, backs it with a hash and expiration in SQLite, and revokes it on logout. SQLite serializes profile updates against checkout. A profile update bumps the cart version and removes a cart whose items fail revalidation. The browser must send the current review ID for each approval stage, and advancing to the high-value stage rotates that ID. Recovery checks for a still-unresolved placement by account before saving a new placement attempt, including from another session.

Session replacement retires the previous browser session and revokes its
account MCP credential. The account's cookie can remain for 32 hours from
sign-in. Authorization still expires after eight hours. The extra cookie
lifetime preserves the 24-hour read-only lookup after a late placement
attempt. The original cookie and database are required for browsing that
recovery record. Signing out discards the browser cookie, and account
history can show committed orders after signing in again.

Genie provides an optional cart-version precondition when it edits a cart
through MCP. The write transaction validates it before applying mutations.
A stale version fails closed even when another session belongs to the same
account. Existing MCP clients can omit the precondition. Unknown outcomes
block another Genie placement for that account during the recovery window.
The rejection shows the window's end and directs the user to check the
original browser or account order history. The app continues to treat
missing results as unknown.

The SQLite migration ledger records successful additive migrations in one
transaction. Legacy commerce tables bootstrap before the ledger runs. The
official data and PostgreSQL formats remain independent release gates.

Signing in or starting a new development identity retires the prior active
browser session and revokes its account MCP credential. Requests waiting on
its session lock recheck retirement and expiry. Account cookies outlive their
eight-hour authorization only to preserve the existing 24-hour read-only
recovery window for late placement attempts. The recovery capability does not
restore login or approval. SQLite serializes account recovery reservations.

A blocked placement reports the earlier attempt's recovery expiry and directs
the user to the original browser or account order history. After the 24-hour
window the reservation expires. A missing recovery result remains unknown,
so the expiry itself is not proof of failure. Evaluation output distinguishes
agent, backend and evaluator failures from blocked and indeterminate cases.

The proposed staging topology uses one process and durable local SQLite storage.
A persistent, locking-capable filesystem and verified backups are requirements
of that topology. Hosted ephemeral storage cannot retain user and recovery
state across instance replacement. PostgreSQL remains a future implementation,
not an engine supported by the current application. External HTTPS and proxy
behavior require validation on the selected host. `tools.mcp_smoke` checks the
remote MCP discovery path using two fresh eval identities without placement.

`tools.sqlite_backup` uses SQLite's online backup API into a newly created
file and checks its integrity. It refuses to overwrite an existing backup.
The staging runbook requires protecting backup files and reconciling later
writes before any restore, because restoring an older snapshot can lose order
and recovery records. No production host or filesystem has been tested.

The shared catalog reader treats malformed allergen metadata as unknown.
Search, menu, and cart validation use that interpretation. Invalid prices and
unconfirmed availability are not eligible. A cart that can no longer pass
validation returns its quantities and a review reason without a total.
Quantity reductions and removals with unchanged constraints can repair it
incrementally. Additions, swaps, previews and placement retain full
validation. The browser uses the cart version it displayed to prevent
stale edits.

Identical model-proposed cart mutations are suppressed within a model turn,
even when JSON key order differs. This guard has mocked-provider coverage.
The provider still has no placement tool. If MCP reports placement success,
an error while closing its transport does not erase the verified outcome.

The API and MCP response middleware sets `Cache-Control: no-store` at the
ASGI response boundary, including token issuance, authenticated profiles,
and streamed responses. It leaves the streaming body untouched. The staging
probe defaults to discovery and reads, and its explicit simulated checkout
option uses two newly issued evaluator identities to verify ownership and retry.


The evaluation harness classifies invalid adapter results and inconsistent
outcome statuses as evaluator errors and continues the run. Such cases have
unknown task measurements. This is harness coverage against synthetic inputs,
not an organizer evaluation.

The browser subscribes to an owner-scoped SSE route. It verifies ownership
using the authenticated MCP tracking tool before streaming, sends an initial
simulated status and timeline, and rechecks for changes at five-second
intervals. Terminal states close the stream. Streams have a bounded lifetime
and the browser reconnects. The existing ten-second polling remains a fallback.
Session and approval state remain process-local; persisted order timestamps
allow a signed-in account to resume tracking after restart.

The account-scoped usual suggestion selects a repeated single-item historical
snapshot from at most the latest 100 non-cancelled orders. User action adds
the suggestion via the existing versioned MCP cart mutation; checkout rules
remain unchanged. Multi-item usual orders and model-initiated suggestions
remain open.

Planning review proposals are stored as digests bound to a user, expiry and a
hash of the current cart, profile and catalog. Genie creates a review and
only forwards its ID after an explicit UI action. The existing MCP
`add_to_cart` tool accepts an optional proposal ID. Its application
revalidates the bound state and current commerce policy, updates the cart or
one saved constraint, increments cart version and consumes the proposal in one
SQLite transaction. The model is explicitly denied this optional argument.
External MCP client consent is the host's responsibility.

The no-match evaluator scans up to 200 catalog entries for a one-limit
alternative to saved cart constraints. Genie carries the last tool search's
exact literal query, cuisine and minimum rating into that scan. A shared matcher
classifies dish-name, restaurant-name, both-name and combined-text matches;
this is not semantic relevance. Search-only price
or ETA filters prompt clarification; they are not silently omitted. Basket planning accepts up to four slots of 20 IDs each and
checks at most 1,000 combinations. Unknown and incomplete searches are
reported separately. After full policy validation, repair ranks first by
absolute quantity changes, then literal shared name words, same restaurant,
same listed cuisine, known unit-price difference, total and stable IDs within
the supplied candidate space. Each added dish is compared independently with
its strongest removed-dish match; this is not ingredient or semantic proof.
The UI supports up to four
slots and multiple candidates per slot. Proposal application checks the
conversation revision and process identity as well as current commerce state.
Restart invalidates prior conversation-scoped proposals.

Search evidence is validated as `SearchIntent` before it is retained and
again before alternative review. It records the original unclassified MCP
query and optional separate literal food and restaurant name filters, cuisine,
saved profile/request restrictions, whole-order budget and source, ETA,
quantity evidence and cart version. Genie requires model-selected separate
filter text to appear in the current request; this cannot prove semantic
assignment. When both fields are proposed, a narrow literal “dish at/from
restaurant” relationship is also required; valid paraphrases may need
clarification. City extraction and spice remain unknown where the search cannot
establish them. The existing proposal scope and state digest bind reviews to
the authenticated user and conversation; this representation cannot authorize
an edit or relax a restriction. Recognized ambiguous people counts and
explicit spice requests stop model-directed mutations or search respectively
with a clarification; these narrow guards do not cover arbitrary language.

The additive SQLite migration `004_per_item_budget.sql` stores an optional
per-dish unit-price cap separately from the whole-order cart budget. The
shared commerce snapshot validates both, including at preview and placement;
MCP search and menu also filter by the saved unit cap. Genie budget controls
create a user- and state-bound review, applied through the existing MCP
proposal path after explicit confirmation. A versioned `add_to_cart`
constraints operation is also available to direct MCP hosts. Genie does not permit model-directed use of
that operation or per-dish changes. External hosts remain responsible for
consent. Proposal fingerprints include the cap, and one-limit alternatives
cannot silently relax it. Removing the cap or raising either limit in the UI
is an explicit user action. The migration is repeatable; old previews are
stale after the added snapshot field, and older software does not enforce the
new table, so rollback requires cart reconciliation.

For narrowly recognized user-text requests, typed budget evidence
is produced before provider dispatch and is used only to create the existing
user-, state- and revision-bound budget review. Explicit confirmation still
applies through authenticated MCP. Strict “under” bounds are represented one
paise below the amount. A scope question retains a five-minute, session-only
amount and state fingerprint; the immediate scope answer can create a review
only if the state and expected conversation revision still match inside the
proposal transaction. Explicit scoped order-restriction removal text is
conservatively classified by application code and can only create the existing
owner- and state-bound review; negated, multi-action and scope-ambiguous text
is clarified. It cannot approve that review. A chat request rechecks the
recovery reservation after acquiring its session lock, preventing queued chat
from searching after an unresolved proposal write. The session-only continuation supplies validated explicit
restrictions when that proposal is created. Applying it commits the budget,
order diet, allergens, ETA and unverified-spice flag in the same SQLite
transaction; a model cannot approve the proposal. The order snapshot records
the resulting profile and current-order restrictions. Diet and individual
allergen removals, ETA removal and spice removal each use user- and state-bound
reviews, with profile restrictions unchanged.

Before the HTTP MCP proposal call, Genie reserves an account-scoped journal
row containing only the proposal hash and expiry. The application writes an
APPLIED outcome in the same transaction as proposal consumption; a definite
rejection is recorded separately. While unresolved, the shared SQLite cart,
preview, placement, profile and proposal mutation paths reject other changes.
Recovery reads the journal and authenticated cart and never replays a write.
An absent outcome before expiry remains UNKNOWN, including when a delayed call
has not yet acquired the database lock. At expiry a BEGIN IMMEDIATE lock waits
for an already-running writer; any later proposal transaction checks the expiry
under that lock and cannot apply. Recovery can then report NOT_APPLIED without
changing rows. Database errors return unavailable rather than infer failure.
The journal is per user and survives restart. Account reauthentication restores
access; an expired/lost temporary session has no account to reauthenticate.
These guarantees rely on the same SQLite database and clock being used by Genie
and MCP. External MCP hosts remain responsible for their own consent UI; a
proposal ID cannot prove that a person reviewed it.
 Relative changes and unsupported additional
numeric values require clarification. A new unrelated chat turn
invalidates a pending review, so an unrelated “yes” is not approval. This is a
bounded deterministic interpreter rather than a model or general parser.

Alternative reviews use a deliberately narrow rule for explicit portion
counts adjacent to the model-selected query. When no count is recognized,
the candidate total is displayed as an assumption for one additional portion.
Some ambiguous count patterns cause clarification. This is not general
natural-language quantity extraction; backend cart and checkout validation
still govern any later mutation.

For a bounded set of explicit quantity-edit phrases, a typed edit records the
operation, quantity and optional literal cart-item target. For recognized
ambiguous edits Genie now reads the authenticated MCP cart and asks which item
before invoking the provider. Before a model's cart tool call, Genie also
reads the cart through MCP and verifies that the target
is unique and the proposed operation and quantity agree. The edit is bound to
that cart version. Ambiguous targets cause a focused question, with an
in-memory, session-scoped pending edit that expires after five minutes. A
unique item-name response is applied through MCP with the original version;
other messages do not approve that pending edit. This is a narrow guard, not a
general intent parser, and pending edits do not survive process or session loss.

The cart repair shortcut uses a session-authenticated read-only
`POST /api/genie/repair-choices`: Genie reads `view_cart`, calls the same MCP
`search_restaurants` used by external clients, and verifies the cart version
again. This bypasses only the agent's additional filtering against the entire
existing cart, so an invalid old cart does not hide replacement candidates;
MCP still enforces individual policy and availability. The UI supplies up to
four portion slots to the existing bounded repair proposal, including each old
item and up to 19 available candidates. Proposal creation checks the expected
cart version within its SQLite transaction, and proposal application binds
and revalidates user, cart, profile and catalog. The result is a review, never
placement. Any minimum-change claim is limited to the fully checked candidate
space; an incomplete search is not a proof of infeasibility or optimality.

For an invalid cart, `view_cart` may include per-item current listed prices and
`listed_subtotal_paise` when every listing has a valid integer price. The
checkout fields `unit_price_paise`, `subtotal_paise` and `total_paise` remain
unavailable. This separate information is not a quote, a historical price or
evidence of eligibility. Repair reviews can compare the new basket against
current listings without asserting what an earlier checkout cost. Missing
price or unverified spice results in an unknown planning outcome when no
feasible option can be verified.

For recognized Groq quantity edits, Genie reads the authenticated MCP cart
before calling the provider and supplies only a bounded cart version, item IDs,
item names, quantities, total and relevant numeric limits. Item names remain
untrusted merchant data; addresses, bearer tokens and profile allergen lists
are omitted from this preflight context. Application-origin cart reads and
model-proposed tools have separate trace sources. A proposed edit is still
revalidated against a fresh cart and version in shared commerce. If no cart
update succeeds, provider text cannot assert that it did. This does not force a
model to call a tool. An operator-reported live Groq rerun achieved a two-item
quantity, but its rejected calls did not record reasons; the newer proactive
clarification and diagnostic additions have not been live-provider verified.
The allowlisted diagnostic's `mutation_sent` records that an MCP call began,
not that it committed, and unclassified rejections remain `OTHER`.
# Organizer v1 catalog intake

`tools.import_organizer` maps the supplied private archive to a new SQLite
catalog with original IDs and a provenance marker. `TWIGGY_CATALOG_SOURCE`
can require that marker at startup, preventing silent fixture fallback. The
source has no dish availability field. Strict imports retain unknown
availability and fail closed; opt-in `--availability listed` records a
simulated availability assumption in the catalog and checkout snapshot.
Spice is retained
only when within the documented 1–5 range; optional MCP discovery filtering
is supported, but a persistent numeric spice constraint and clock-based
opening-hours enforcement are not implemented. See
`docs/ORGANIZER_DATA.md` for audit counts and data-sharing limitations.
