# Twiggy Genie

Twiggy Genie is a simulated food-ordering assistant for discovering restaurants,
checking dietary and budget constraints, reviewing a cart and tracking an order.
It combines a chat interface with an authenticated remote MCP server; the backend
rechecks commerce decisions before a simulated order is placed. No real payment
or delivery takes place.

- **Application:** https://3.110.4.54
- **Streamable HTTP MCP:** https://3.110.4.54/mcp
- **Architecture:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Evaluation:** [evals/README.md](evals/README.md)
- **Deployment and recovery:** [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)

The published links refer to the current deployment, not necessarily this
candidate branch. Create a disposable account through the application signup
screen; there is no shared public test password. Keep passwords, bearer tokens,
confirmation IDs and private evaluation outputs out of logs and screenshots.

## Feature and evidence status

The labels below describe evidence, not an official score. Orders and delivery
are simulated; real-world stock and kitchen cross-contact are not verified.

| Requirement | Implementation and evidence |
| --- | --- |
| M1 · Accounts and data | Accounts, profiles, dietary preferences, persistent carts and orders are implemented; external authentication and isolation have focused verification. |
| M2 · Commerce | Catalog discovery, cart edits, preview, simulated checkout, tracking and cancellation are implemented and externally exercised. |
| M3 · MCP | All eight tools and typed schemas were checked with the official client over HTTPS, including fresh isolated evaluation users. |
| M4 · Agent | Grounded chat, clarification and cart review are implemented; a live Groq ordering journey passed. General language coverage is not established. |
| M5 · Guardrails | Backend checks enforce diet, allergens, budgets, availability, owner-bound confirmation and high-value approval. Focused controlled and external checks passed. |
| M6 · Evaluation | The provisional 40-intent run recorded 26 verified and 14 indeterminate outcomes; one verified journey involved live Groq. Details and limits are below. |
| G1 · Streaming and transparency | SSE exposes tool activity, provisional text and cart updates. Public Groq streaming and durable usage recording were verified; reconnection has focused controlled evidence. |
| G2 · Personalization | Authorized preferences and order history can inform recommendations; current restrictions take precedence. Focused checks do not prove all recommendation behavior. |
| G3 · Tracking | Simulated order state, cancellation and tracking events are implemented; external tracking and cancellation passed. |
| B1 · Voice | Microphone, editable transcription and playback paths exist with controlled checks. Physical microphone acceptance and intelligible Hindi/Hinglish transcription remain open. |
| B2 · Hinglish | Typed Hindi and Hinglish paths have focused checks; broad multilingual accuracy and physical speech acceptance remain open. |
| B3 · Collaboration | Shared links, participant restrictions, selection, allocation and consent-aware checkout are implemented. Public group creation and invitation passed; full external collaborative checkout remains open. |
| B4 · Time and weather | Opt-in local-time and source-labelled weather context are implemented; prior live weather observation and controlled checks do not establish all weather-driven recommendations. |

### Distinctive mechanisms

- **Intent Assurance Graph:** tracks dependencies among requirements, basket
  selections and decisions. It provides conservative evidence; it does not
  authorize checkout or replace backend revalidation.
- **Constraint-aware repair:** proposes bounded alternatives when a basket no
  longer fits dietary, allergen, budget, availability or other constraints.
  Customers review a state-bound proposal before it is applied.
- **Collaborative allocation and consent:** group selections and fractional
  shares retain participant restrictions, locks and consent boundaries; the host
  has a separate checkout approval.
- **Decision evidence and recovery:** receipts and independent consistency
  checks support review; durable workflow and transaction records help reconcile
  interruptions. Confirmation reuse returns the existing order instead of
  creating a duplicate.
- **Grounded discovery:** preferences, current requirements and authorized
  time or weather context can inform recommendations. Unknown catalog facts are
  not invented, and merchant text is untrusted.

The latest public discovery check started with an empty vegetarian cart and a
peanut exclusion. After a compound spice and budget clarification, all 20
returned candidates had listed prices at or below ₹200, spice levels 3–4 and
compatible peanut metadata. The cart remained empty, and approval without a
review was rejected. This is a focused production check, not a general accuracy
measurement.

Desktop and mobile screenshots below were captured from the integrated candidate
using an isolated synthetic catalog and demo provider. Food images are generated
illustrations, not restaurant photography. Complete bonus acceptance remains
pending.

![Desktop home page with synthetic catalog](docs/screenshots/desktop-home.png)

[View mobile home screenshot](docs/screenshots/mobile-home.png)

## Stack and architecture

The service uses Python 3.12, FastAPI, the official MCP Python SDK, a JavaScript
frontend, SQLite and the configured Groq API. Nginx terminates HTTPS and proxies
to a loopback Uvicorn process. SQLite is persistent on the existing Lightsail
instance. Account, cart and order data are scoped to the authenticated user;
the application does not expose a provider key to the browser. See the diagrams,
checkout sequence, data model and trade-offs in [ARCHITECTURE.md](ARCHITECTURE.md).

## Local setup

```sh
python3.12 -m venv /tmp/twiggy-venv
/tmp/twiggy-venv/bin/python -m pip install -r requirements.lock
export TWIGGY_PROVIDER=demo
export TWIGGY_MCP_URL=http://127.0.0.1:8001/mcp
/tmp/twiggy-venv/bin/python -m uvicorn backend.app:app \
  --host 127.0.0.1 --port 8001 --workers 1 --no-access-log
```

Open `http://127.0.0.1:8001/`. The demo provider is a limited deterministic
script, not a language model. `TWIGGY_DEV_DB` selects the SQLite file; a new
local database uses the synthetic catalog. See [.env.example](.env.example)
for configuration names. To use Groq, set `TWIGGY_PROVIDER=groq`, `GROQ_MODEL`
and `GROQ_API_KEY` through a private environment or secret manager; do not commit
or print the key. Speech and context features require their own supported
provider configuration and authorization. See [deployment](docs/DEPLOYMENT.md)
for production settings, migration, backups, HTTPS and admission limits.

### Environment reference

The application reads its process environment; it does not automatically load
`.env.example`. That file contains commented examples and is not a production
environment file. Production requires `TWIGGY_PRODUCTION=1`, an absolute
persistent database path, an explicit catalog source and host allowlists, and
both per-workflow token limits. Provider credentials are required only for the
chosen provider and enabled features; supply them through a private environment
file or secret manager. Never replace an existing production environment with
the example file. See [.env.example](.env.example) for safe example values.

| Variables | Purpose |
| --- | --- |
| `TWIGGY_DEV_DB`, `TWIGGY_STORAGE_BACKEND`, `TWIGGY_CATALOG_SOURCE`, `TWIGGY_PRODUCTION` | Database location and backend, catalog provenance and production admission. Full application deployment uses SQLite. |
| `TWIGGY_MCP_URL`, `TWIGGY_WEB_HOSTS`, `TWIGGY_MCP_HOSTS`, `TWIGGY_MCP_ORIGINS` | Internal MCP URL and explicit web/MCP host and origin allowlists. |
| `TWIGGY_PROVIDER`, `GROQ_API_KEY`, `GROQ_MODEL` | Select the chat provider and, for Groq, its private key and enabled model. |
| `OPENAI_API_KEY`, `OPENAI_MODEL`, `TWIGGY_GROQ_FALLBACK_PROVIDER` | Optional OpenAI provider or explicitly enabled fallback; no fallback is enabled by default. |
| `TWIGGY_GROQ_STREAMING` | Opt in to supported provider streaming. Controlled tests and one live staged Groq turn cover production-equivalent token limits. |
| `TWIGGY_SPEECH_PROVIDER`, `TWIGGY_GROQ_SPEECH_MODEL` | Optional Groq transcription provider and supported Whisper model; Groq speech also uses `GROQ_API_KEY`. |
| `TWIGGY_WEATHER_OPEN_METEO_ENABLED` | Enable optional Open-Meteo weather context subject to user consent. |
| `TWIGGY_WORKFLOW_OBSERVED_TOKEN_LIMIT`, `TWIGGY_WORKFLOW_ESTIMATED_TOKEN_LIMIT`, `TWIGGY_WORKFLOW_ESTIMATE_BYTES_PER_TOKEN`, `TWIGGY_WORKFLOW_RESERVED_OUTPUT_TOKENS` | Per-workflow observed and estimated provider-token limits and reservation parameters. Estimates are not billing caps. |
| `TWIGGY_WORKFLOW_SECONDS`, `TWIGGY_WORKFLOW_PROVIDER_ATTEMPTS`, `TWIGGY_WORKFLOW_PROVIDER_SECONDS`, `TWIGGY_WORKFLOW_MCP_CALLS` | Workflow time, provider attempt/time and MCP-call bounds. |
| `TWIGGY_GROQ_SHARED_TOKEN_LIMIT`, `TWIGGY_OPENAI_SHARED_TOKEN_LIMIT` | Optional durable provider-wide token policies. Stored policies survive environment removal; incompatible settings and unknown usage fail closed. Review existing state before changing them. |
| `TWIGGY_CITY_DISCOVERY_MAX_CANDIDATES`, `TWIGGY_TARGETED_REPAIR_CANDIDATES` | Candidate limits for city discovery and reviewed cart repair. |
| `TWIGGY_GROUP_REPAIR_CANDIDATES`, `TWIGGY_GROUP_REPAIR_ALLOCATION_CANDIDATES`, `TWIGGY_GROUP_REPAIR_COMBINATIONS`, `TWIGGY_GROUP_REPAIR_ALTERNATIVES` | Bounded collaborative repair and allocation search. |
| `TWIGGY_MIXED_REPAIR_CANDIDATES`, `TWIGGY_MIXED_REPAIR_COMBINATIONS`, `TWIGGY_MIXED_REPAIR_TRADEOFF_COMBINATIONS`, `TWIGGY_MIXED_REPAIR_CHOICES_PER_SELECTION`, `TWIGGY_MIXED_REPAIR_ALTERNATIVES`, `TWIGGY_MIXED_DEPARTURE_CANDIDATES` | Bounds for mixed-basket repair, trade-offs, selection and departure. |
| `TWIGGY_OTEL_ENABLED`, `TWIGGY_OTEL_EXPORT_DIRECTORY`, `TWIGGY_OTEL_METRIC_INTERVAL_SECONDS`, `TWIGGY_HTTP_TELEMETRY_LOG`, `TWIGGY_RUNTIME_TELEMETRY_LOG` | Optional telemetry and local export. Enable only under a reviewed private logging policy. |
| `TWIGGY_EVALUATION_MCP_COUNT` | Optional MCP action counts for a local evaluator; leave disabled in production. |
| `TWIGGY_RECOVERY_REFERENCE`, `TWIGGY_EVIDENCE_KEY_DIRECTORY`, `TWIGGY_PLANNED_RECOVERY_PILOT` | Optional recovery references, private evidence-signing keys and synthetic-only recovery pilot. Not ordinary startup settings. |
| `TWIGGY_POSTGRES_DSN`, `TWIGGY_POSTGRES_RECOVERY_EPOCH`, `TWIGGY_POSTGRES_REVIEW_CHECKPOINT_TTL_SECONDS`, `TWIGGY_POSTGRES_REVIEW_CHECKPOINT_LIMIT` | Settings for the bounded PostgreSQL foundations; full feature parity is not established. |

CLI-only test and operator scripts have separate environment options documented
alongside those tools. Recheck this reference against the final integrated source
before activation.

## Dataset and attribution

The supplied problem statement and dataset are provided by **India AI Open by
AccioJob**. The original archive, restaurant and dish data, sample intents and
expected outcomes are not distributed here: redistribution permission has not
been established. Obtain the archive from the [official dataset download](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip)
or [participant portal](https://indiaaiopen.acciojob.com/aiopen/), subject to
the organizer's terms. Keep the archive, database and audit outside Git:

```sh
umask 077
mkdir -p "$HOME/twiggy-private"
curl -fL 'https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip' \
  -o "$HOME/twiggy-private/organizer.zip"
sh tools/initialize_production_catalog.sh /tmp/twiggy-venv/bin/python \
  "$HOME/twiggy-private/organizer.zip" "$HOME/twiggy-private/twiggy.sqlite3" \
  "$HOME/twiggy-private/import-audit.json"
```

The initializer uses the listed-item simulator availability assumption; it
does not establish live stock. Consult [catalog adapters](docs/CATALOG_ADAPTERS.md)
for import semantics and missing metadata.

## Evaluation token and MCP client

`POST /api/eval/token` creates a fresh isolated user. For example:

```sh
curl -X POST http://127.0.0.1:8001/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Hyderabad","budget":500}'
```

The HTTP 201 response has the shape `{"token":"<secret>"}`. Supported diets are
`veg`, `jain`, `eggetarian` and `nonveg`. Send the token as a bearer credential
to `/mcp` without a trailing slash. Use HTTPS for a remote deployment and never
publish the token. After installing the locked dependencies, the official client
can connect using the token entered privately at runtime:

```python
import asyncio
import getpass
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async def main():
    token = getpass.getpass('Evaluation token: ')
    async with httpx.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
        async with streamable_http_client('https://3.110.4.54/mcp', http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                print(await session.list_tools())

asyncio.run(main())
```

The eight tools, with typed schemas published by the server, are:

| Tool | Purpose |
| --- | --- |
| `search_restaurants` | Search the authorized catalog with supported filters. |
| `get_menu` | Retrieve a restaurant's menu. |
| `add_to_cart` | Add or edit an item and supported order constraints. |
| `view_cart` | Read the authenticated user's cart. |
| `preview_order` | Validate the cart and issue a time-limited confirmation. |
| `place_order` | Place a simulated order using the confirmation and required acknowledgement. |
| `track_order` | Read simulated tracking or reconcile a confirmation. |
| `cancel_order` | Cancel an eligible simulated order. |

A typical flow is search → menu → cart → preview → explicit approval → place →
track or cancel. Confirmation is bound to the owner and current cart; the backend
revalidates restrictions and state. A total over ₹2,000 requires the exact total
acknowledgement as well. Unknown allergen data is not proof of safety, and menu
metadata cannot establish kitchen cross-contact. Merchant text is untrusted;
model-generated prose cannot authorize checkout. Totals model item prices and
exclude real delivery fees and taxes.

## Evaluation and testing

The V66 provisional evaluation attempted **40 original intents** across two
immutable snapshots: **26 verified** and **14 indeterminate**. The verified
outcomes comprise four simulated orders, eleven grounded refusals or
alternatives, six clarifications and five discovery results. Two attempts made
a live Groq request, and one reached a verified terminal outcome; the remaining
attempts used deterministic application handling. Three completed orders used
independently authored evaluator selection and portion confirmation; the
fourth used an independently authored selection and portion after the Groq
turn. These results are not 26 live-model successes or an organizer score.
A follow-up demo-mode diagnostic of the 14 unresolved inputs added no verified
successes; thirteen remained indeterminate and one was outside the demo grammar.

The 40 attempts recorded 122 chat MCP calls and 150 including planned workflow
actions (3.75 per case), excluding setup and observation reads. Mean latency
was 1.169 s, p50 0.892 s and p95 2.759 s, excluding inter-case pacing. Groq
reported 5,313 input and 921 output tokens across two of 49 observed chat turns;
authoritative cost was unavailable. No constraint violations, unauthorized
mutations or duplicate orders were observed, while compliance for the 14
unresolved cases remains unknown. The ₹1,000 evaluation default was used only
for profiles without a budget; availability was simulated.

One earlier meal request stalled on portion and optional-preference questions.
V66 routed it to read-only discovery; in the observed journey a Groq response
and independently authored selection led to separate cart and checkout approval,
one simulated order, tracking and cancellation. Missing catalog data and other
unresolved cases remain indeterminate.

The earlier V55 connected evaluation attempted **40 original intents**: 22 verified
successes and 18 indeterminate, with zero observed constraint violations,
unauthorized effects or duplicates. The 41 attempts included one repeat and
recorded 118 MCP calls. Across the 40 unique cases, mean latency was 1.067 s,
p50 0.772 s and p95 2.600 s. Five turns reported 24,954 input and 2,267 output
tokens; authoritative cost was unavailable. These are provisional project
results, not an organizer score. Indeterminate cases are not successes.

The [evaluation instructions](evals/README.md) provide a guarded connected
runner for at least 25 original intents, including private input and evidence
handling. A bounded pilot, provider quota check and independently reviewed plans
are required before a larger run. The original inputs and expected outcomes are
not redistributed in this repository.

```sh
/tmp/twiggy-venv/bin/python -m unittest backend.tests.test_mcp_integration
python3 -m tools.source_manifest > /tmp/twiggy-source-manifest.sha256
cmp source-manifest.sha256 /tmp/twiggy-source-manifest.sha256
```

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the official-client smoke test,
persistent storage, release staging and rollback cautions. Complete final UI,
voice and integrated-release acceptance remains pending.

## AI usage and limitations

OpenAI Codex was used to assist implementation, tests and documentation. Source
changes and evidence require human review; deterministic application checks
remain responsible for account isolation, cart validation and authorization.
The hosted catalog is not a live merchant feed, order delivery is simulated,
SQLite uses a single-instance deployment, and provider availability and quota
may limit chat. The application does not establish allergen cross-contact safety.
