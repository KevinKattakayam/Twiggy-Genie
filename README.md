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

| Area | Status and evidence |
| --- | --- |
| Accounts, profiles, cart and simulated orders | Implemented. Authenticated external MCP checkout, tracking, cancellation and restart persistence have been verified. |
| MCP and confirmation | All eight required tools were verified with an official client. Checkout is validated by backend code; totals above ₹2,000 require additional acknowledgement. |
| Chat and constraints | A live Groq chat journey completed with Jain, peanut-excluding and whole-order budget requirements, explicit review and approval, tracking and cancellation. This does not establish correctness for every input. |
| Tracking and streaming | Simulated tracking events were verified. Progressive provider text under the production token budget remains unverified. |
| Personalization, multilingual and collaboration | Implemented with focused evidence; full external collaborative checkout and broad multilingual acceptance remain open. |
| Voice | Implemented and controlled checks passed. Physical microphone use and intelligible Hindi/Hinglish transcription remain unverified. |
| Novel intent assurance, clarification, repair and evidence | Further improvements are being prepared on a separate development branch; they are not yet part of the deployed release. |

The actual final interface screenshots and final integrated acceptance results are
pending. See the evaluation section for the measured results; no official score
or complete bonus acceptance is claimed.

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

The V55 connected evaluation attempted **40 original intents**: 22 verified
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
