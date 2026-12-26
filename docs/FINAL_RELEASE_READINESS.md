# Release readiness — updated 26 December 2026

The latest code acceptance used a pinned, network-disabled container: 594
backend tests passed, as did 20 discovery cases, 11 conversation cases, eight
single-candidate differential cases and seven connected flagship checks with
synthetic data and scripted provider behavior. A 40-case organizer diagnostic
using the scripted provider reported 22 successes and 18 indeterminate cases;
five cases had an observable constraint check and no violations were observed
among those checks. Source availability was absent and the diagnostic used the
explicit listed-item simulator policy. This is not a live-model score.

An operator-run Groq full flagship on source manifest
`04027a47c17052fcea68e755862c17c431398be05812659008b5e7fbd8dac6ed`
reported eight checks passed: the initial intent used live interpretation,
while allocation and repair used deterministic workflow routing. The configured
model was `openai/gpt-oss-120b`; the response interface did not report a model
identity or billing data. Broad live-model workflows and organizer acceptance
remain unexecuted. Chrome failed to start with its sandbox inside both attempted
isolated environments, before either browser workflow reached a viewport.
No persistent host, verified external MCP endpoint or reviewed current-source
publication is available. This remains a partial development candidate, not
production, security, disaster-recovery or hackathon acceptance.

The following material is historical and may describe older source revisions.

Subsequent offline audit: two historical organizer runs cover 26 distinct
attempted records; 25 completed: 7 success, 4 agent failure, 14 indeterminate;
one provider timeout did not complete. These are local first-turn judgments,
not official scores, and predate the current allergen-routing correction. The
previous aggregate labeled every non-null violation flag as a known constraint
check, including unchecked agent failures. The revised evaluator reports
cases with observed constraint predicates separately from the old flag count;
for these historical results those counts are 3 and 11 respectively.
Historical files and outcomes remain unchanged. Post-correction live, full
regression, connected and browser acceptance have not yet been performed.

For the updated operator sequence, fresh private pointers, 25-intent plan,
continuation and evidence backup, see [release execution](RELEASE_EXECUTION.md).

This is a release candidate, not an externally accepted deployment. The
operator reports 335/335 backend tests in 67.691 seconds. Earlier connected
HTTP/MCP, hybrid live flagship, and desktop/mobile browser passes predate the
ordinary-ordering changes. Rerun connected and browser acceptance on this
revision. The independent deterministic catalog check passed 17/17 on this
revision; it is not an HTTP or model test. The current environment could not
bind loopback for the connected run. Browser monitor and cleanup unit checks
passed, but are not browser acceptance.

The independent synthetic ordinary live run observed a Jain candidate, a
question needing relevance review, and an allergen-conflict explanation; all
three carts remained unchanged and no orders were present. The targeted private
organizer-v1 local judge passed intent 3 with one known constraint check and
zero violations. Its journal records deterministic `ALLERGEN_MATCH` and
available alternatives, with no provider completion. The previous five-case
pilot had one success, one agent failure, two indeterminate and one provider
failure. Neither run is an official competition score or a full organizer
pass. Timing values are not a controlled benchmark.

## Product and limits

The eight MCP tools are `search_restaurants`, `get_menu`, `add_to_cart`,
`view_cart`, `preview_order`, `place_order`, `track_order`, and `cancel_order`.
Genie supports ordinary conversational discovery, profile-aware filtered
recommendations and a deterministic exact-listing allergen-conflict guard.
Ambiguous and unknown allergen information do not establish safety;
cross-contact cannot be ruled out. Structured meal revisions require review;
allocation is independently verified; repair minimizes disruption within its
bounded search, without a global-optimality claim. Checkout requires explicit
approval. State-aware routing can use live model interpretation and
deterministic workflows; tests distinguish them. Provider failures return safe
messages without automatic retry or model switching. Explicit private source
diagnostics are disabled by default and have no public activation endpoint.

The organizer catalog contains 120 restaurants and 3,000 dishes across six
cities. Its listed-availability mode is a simulator assumption, not live stock;
strict mode treats missing availability as unknown. Missing allergen data is
not an empty list. Delivery ETA needs a delivery point and a valid estimate;
unknown values cannot satisfy a hard bound. Qualitative spice is not an
invented numeric level. Ordering and payment are simulated. SQLite requires
one worker and durable locking-capable storage. Live model quota and rate
limits remain account-specific.

The supplied archive README instructs seeding the commerce API with its data,
preserving organizer IDs for automated tests, and evaluating at least 25
intents end to end. A synthetic-only deployed catalog therefore cannot be
claimed to satisfy that data requirement. The archive does not state
redistribution terms. Obtain clarification before putting the archive or
derived dataset in a public repository; deployment seeding and permission
should be reconciled with the participant-specific brief. Do not run the
25-intent evaluation until the corrected five-case pilot is reviewed and time
and quota permit.

## Preserve private evidence

The sandbox cannot write the laptop's private home directory. On the laptop,
from this project, run the exclusive allowlisted backup below. It rejects an
existing destination or non-private parent, creates owner-only files, and
verifies each SHA-256. It includes the unsuccessful pilot as well as corrected
results. Do not copy databases, archives, logs or credentials. The earlier
23-file backup is separate and is not overwritten.

```sh
cd "$TWIGGY_PROJECT_DIR"
umask 077
/tmp/twiggy-env/bin/python -m tools.backup_release_evidence \
  "$HOME/twiggy-private-evidence/final-organizer-20261222" --final-organizer \
  --source "ordinary_synthetic=$TWIGGY_ORDINARY_EVIDENCE" \
  --source "organizer_intent3=$TWIGGY_ORGANIZER_INTENT_EVIDENCE" \
  --source "organizer_previous_pilot=$TWIGGY_ORGANIZER_PILOT_EVIDENCE"
cat "$HOME/twiggy-private-evidence/final-organizer-20261222/manifest.json"
```

## Current-revision connected and browser checks

No provider quota is consumed. Both use the independent synthetic fixture and
mocked provider; each needs its own fresh directory. First:

```sh
cd "$TWIGGY_PROJECT_DIR"
umask 077
RUN_DIR="$(mktemp -d /tmp/twiggy-connected-current.XXXXXXXX)"
rmdir "$RUN_DIR"
/tmp/twiggy-env/bin/python -m tools.connected_flagship_acceptance --output "$RUN_DIR" --port 18883
cat "$RUN_DIR/result.json"
```

For browser acceptance start this in terminal 1 (Node 22+ and Chrome are
needed in terminal 2). The shared pointer is exclusive and must not already
exist; stop the server with Ctrl-C after reviewing results.

```sh
cd "$TWIGGY_PROJECT_DIR"
set -eu
umask 077
RUN_DIR="$(mktemp -d /tmp/twiggy-browser-current.XXXXXXXX)"
/tmp/twiggy-env/bin/python -m tools.import_catalog --format json \
  --mapping data/fixtures/independent_catalog/mapping.json \
  --restaurants data/fixtures/independent_catalog/restaurants.json \
  --dishes data/fixtures/independent_catalog/dishes.json \
  --source independent-synthetic-v1 --availability strict \
  --audit "$RUN_DIR/import-audit.json" --database "$RUN_DIR/catalog.sqlite3"
ln -s "$RUN_DIR" "/tmp/twiggy-browser-current-${UID}"
/tmp/twiggy-env/bin/python -m tools.connected_flagship_acceptance --serve \
  --output "$RUN_DIR" --database "$RUN_DIR/catalog.sqlite3" --port 18884
```

```sh
cd "$TWIGGY_PROJECT_DIR"
RUN_DIR="$(readlink -f "/tmp/twiggy-browser-current-${UID}")"
TWIGGY_BROWSER_PYTHON=/tmp/twiggy-env/bin/python \
  node tools/browser_flagship_smoke.mjs http://127.0.0.1:18884 "$RUN_DIR" "$RUN_DIR/catalog.sqlite3"
cat "$RUN_DIR/browser-results.json"
```

## Paced five-intent pilot, only after quota confirmation

This is a separate fresh private organizer instance, never an external
deployment. Stop after a provider failure; do not retry automatically. In
terminal 1, export the existing `GROQ_API_KEY` privately first:

```sh
cd "$TWIGGY_PROJECT_DIR"
set -eu
: "${GROQ_API_KEY:?Export the existing Groq credential privately first}"
umask 077
RUN_DIR="$(mktemp -d /tmp/twiggy-organizer-paced.XXXXXXXX)"
ARCHIVE="$PWD/private_inputs/organizer/1797832421911-twiggy_genie_v1.zip"
/tmp/twiggy-env/bin/python -m tools.import_organizer "$ARCHIVE" --availability listed \
  --output "$RUN_DIR/import-audit.json" --database "$RUN_DIR/organizer.sqlite3"
ln -s "$RUN_DIR" "/tmp/twiggy-organizer-paced-${UID}"
CORRELATION="$(/tmp/twiggy-env/bin/python -c 'import secrets; print(secrets.token_hex(16))')"
export TWIGGY_DEV_DB="$RUN_DIR/organizer.sqlite3" TWIGGY_CATALOG_SOURCE=organizer-v1
export TWIGGY_PROVIDER=groq TWIGGY_MCP_URL=http://127.0.0.1:8001/mcp GROQ_MODEL=openai/gpt-oss-120b
/tmp/twiggy-env/bin/python -m tools.organizer_diagnostic_server \
  --database "$TWIGGY_DEV_DB" --journal "$RUN_DIR/provider.jsonl" \
  --archive "$ARCHIVE" --ids 1,2,3,4,5 --correlation "$CORRELATION" --port 8001
```

Terminal 2: choose pacing only after verifying the account's request and token
limits. It does not override a provider retry-after and does not resume errors.

```sh
cd "$TWIGGY_PROJECT_DIR"
RUN_DIR="$(readlink -f "/tmp/twiggy-organizer-paced-${UID}")"
read -r -p 'Verified inter-case delay in seconds: ' PACE
/tmp/twiggy-env/bin/python -m evals.organizer_tasks \
  private_inputs/organizer/1797832421911-twiggy_genie_v1.zip \
  --url http://127.0.0.1:8001 --allow-loopback-http --provider groq \
  --ids 1,2,3,4,5 --inter-case-seconds "$PACE" \
  --output "$RUN_DIR/result.json" --diagnostics "$RUN_DIR/evaluation.jsonl"
cat "$RUN_DIR/provider.jsonl"
/tmp/twiggy-env/bin/python -m json.tool "$RUN_DIR/result.json"
```

Review the pilot before any expanded evaluation; indeterminate is not a pass.

## Repository, publication and official rules

The [public rules](https://acciojob.com/aiopen/rules) require a fresh repo
after the brief unlock, a repo and live link plus three lines by 26 December
11:59 p.m. IST, and live-link availability through 31 January. They describe a
15–20 minute one-attempt AI walkthrough with camera and mic. They do not give
the participant-specific unlock time, dataset redistribution permission, or
establish the visibility needed for a specific judge. Confirm those with the
actual brief or organizer. The intended GitHub repository returned 404 to the
available connection; that does not prove it does not exist. Obtain authenticated
creation time, visibility, history and judge access. No Git metadata is in this
workspace.

Candidate publication manifest, subject to file-by-file review:

* Application: `backend/*.py`, `backend/migrations/*.sql`, `frontend/`,
  `data/fixtures/restaurants.json`, `requirements.lock`, `requirements.txt`.
* Reproducibility: reviewed `backend/tests/*.py`, `evals/*.py`, independently
  authored `data/fixtures/independent_catalog/`, and needed `tools/*.py` and
  browser test scripts. Review private-path references and remove unnecessary
  local evidence tooling from the published selection.
* Documentation: reviewed `README.md`, `ARCHITECTURE.md`, `docs/DEPLOYMENT.md`,
  `docs/REQUIREMENTS.md`, and only other docs needed by the selected paths;
  `deploy/*.example` are unconfigured templates. Review `.env.example`.
* Exclude `private_inputs/`, organizer archives and derived organizer datasets,
  databases and journals, secrets, `.env` files, server logs, browser
  profiles/screenshots, virtual environments, caches, generated build files,
  old root prototype assets and unnecessary research documents. Review all
  fixture licenses and every staged path and history before publication.

The [enumerated candidate paths](PUBLICATION_MANIFEST.txt) are a review plan,
not an assertion that each candidate has been cleared for release. Resolve
README and documentation links and test dependencies against the exact staged
selection, then follow the staged-file and secret scans in SUBMISSION.md.

## Deployment and external checks

The reviewed systemd/Caddy templates need an authorized host, hostname/DNS,
TLS, service account, private environment file and credentials, one worker,
shared persistent SQLite with reliable locking, backups and restore rehearsal,
trusted proxy settings, explicit host/origin allowlists, and edge rate limits.
No host is selected or configured. [Render's documentation](https://render.com/docs/disks)
states persistent disks require a paid service; its free ephemeral filesystem
does not satisfy the SQLite persistence requirement. No verified free durable
host has been selected. An already-owned durable Linux host or an authorized
paid disk-backed host are alternatives; do not provision or enable billing
without authorization.

Once an authorized synthetic staging service is deployed, on an external
client with dependencies installed set the actual HTTPS origin interactively:

```sh
read -r -p 'Authorized HTTPS origin: ' ORIGIN
/tmp/twiggy-env/bin/python -m tools.availability_check "$ORIGIN"
/tmp/twiggy-env/bin/python -m tools.mcp_smoke "$ORIGIN"
/tmp/twiggy-env/bin/python -m tools.mcp_smoke "$ORIGIN" --simulated-checkout
```

The last command creates and cancels an order; use only an authorized
disposable synthetic catalog. The SDK smoke checks eight named input/output
schemas, unauthorized rejection, cross-account isolation, simulated placement,
owner lookup and same-order retry. It does not test restart persistence.
For restart persistence, use one disposable account in the browser, record
its simulated order ID privately, have the authorized host operator restart the
single service (`sudo systemctl restart twiggy` on the configured host), sign
back in as the same account and verify tracking/history of that order. Check
desktop and mobile browser access, secure cookies, host/origin rejection and
SSE through the real proxy. No claim of a completed external check follows from
these instructions. See DEPLOYMENT.md for full recovery and rollback gates.

## Walkthrough preparation

Within the official 15–20 minute walkthrough, demonstrate: (1) grounded
ordinary discovery; (2) an allergen conflict and catalog-filtered alternative;
(3) reviewed multi-meal intent; (4) independently verified allocation;
(5) a labeled synthetic disruption; (6) bounded repair preserving unaffected
slots; (7) explicit simulated checkout approval; (8) tracking and idempotent
transaction assurance; and (9) SDK tool discovery plus evidence. Explain which
steps use live inference, deterministic logic or mocks, and the limits above.
Use disposable synthetic data and do not expose credentials or private evidence.

For these examples, set `TWIGGY_PROJECT_DIR` to the reviewed local source directory. Historical results are not current deployment acceptance.
