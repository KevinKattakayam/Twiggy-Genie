# Deployment rehearsal

For a compact, review-only list of host decisions, configuration names and
external checks, see [the staging release packet](RELEASE_PACKET.md).

Use Python 3.12 and the tested dependency versions in `requirements.lock`.
Install with `python -m pip install -r requirements.lock`. Set the variables
in `.env.example` through your process supervisor or secret manager. Start
one Uvicorn worker with `uvicorn backend.app:app --host 127.0.0.1 --port 8001 --no-access-log`.
Use a private persistent directory for `TWIGGY_DEV_DB`; both Genie and MCP
must see the same SQLite file. Startup applies the additive SQLite schema
files. Back up an existing DB using the SQLite backup API before release.
Keep one worker because interactive approval state lives in process memory.

For an HTTPS staging rehearsal, preserve the original Host at the proxy and
pass the HTTPS scheme from a trusted proxy address. Configure Uvicorn
`--forwarded-allow-ips` to that address only. Set explicit public
`TWIGGY_WEB_HOSTS`, `TWIGGY_MCP_HOSTS` and, if needed, browser
`TWIGGY_MCP_ORIGINS`. Keep server-side `TWIGGY_MCP_URL` on loopback when
the proxy and app share a host. Use HTTPS externally and verify Secure,
HttpOnly and SameSite cookie attributes there. Keep eval tokens and account
passwords out of request logs and error monitoring.

Check `/health` for liveness and `/ready` for readable database schema and
catalog. Run the README's official SDK example and exercise preview, place
and track from a fresh eval identity. Verify an incorrect Host or Origin and
a missing token are rejected. Configure proxy request size and rate limits
for signup, login and eval-token creation. The evaluator's request shape
requires no shared secret. Coordinate rate limits with the organizer and
test them with the real acceptance traffic before exposing the service.

For a practical judging-period availability check from an authorized external
monitor, run `python -m tools.availability_check https://STAGING_HOST` on a
schedule chosen by the operator. It checks only non-mutating liveness and
readiness, exits nonzero on failure, and prints no response bodies. It does
not verify MCP, provider quota or complete ordering. Decide who receives and
acts on a failure before relying on monitoring; no notification service is
configured by this project.

PostgreSQL has a bounded application adapter, not full feature parity; see
[the PostgreSQL application slice](POSTGRESQL_APPLICATION_V12.md) and the V21
catalog note below. Use SQLite for the full customer workflow described here.
SQLite rehearsal requires a single instance and a persistent volume. External
HTTPS interoperability and actual deployment remain unverified.

The V35 disposable local restart test exercises the actual official MCP client
against a separate application process: an authenticated cart survives a
restart, a simulated order survives an SQLite backup restored into an isolated
database, a different account is denied access, and cancellation in the
restored copy does not alter the original. It does not simulate loss of a
production disk, restore unbacked transactions, test HTTPS, or establish
independent disaster recovery. Run it in an environment that permits loopback:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 python -m unittest backend.tests.test_deployment_restart_v35
```

## Repeatable local setup

To prepare an update without changing the running service, stage a reviewed
source tree and create a private database backup using new destination paths:

```sh
python -m tools.stage_release --source /srv/twiggy/candidate \
  --destination /var/lib/twiggy/releases/RELEASE_ID \
  --database /var/lib/twiggy/twiggy.sqlite3 \
  --backup /var/lib/twiggy/backups/RELEASE_ID.sqlite3 \
  --manifest-sha256 EXPECTED_MANIFEST_SHA256
```

Run staging as the service user with private release and backup directories.
The command verifies the manifest and all staged files, rejects existing paths,
and checks backup integrity. It does not activate the candidate. Validate its
dependencies, migrations and workflows on a separate restored copy first.
Retain the running source tree and backup. A rollback after database migrations
requires checking old-source schema compatibility. Restoring the backup can
discard later transactions and requires a separate recovery decision.

For an organizer-backed deployment, initialize a new private persistent database
and an audit file outside the source tree. The listed availability policy treats
listed dishes as available in the simulator. Keep both files private.

```sh
sh tools/initialize_production_catalog.sh /srv/twiggy/venv/bin/python \
  /private/organizer.zip /var/lib/twiggy/twiggy.sqlite3 /private/import-audit.json
```

Set the values in `deploy/twiggy.env.example` using a private environment file.
The production switch enables per-process per-client limits on signup, login,
chat, speech transcription and evaluation-token creation. Configure a trusted reverse proxy to forward verified
client addresses, and independently test edge limits against expected judge
traffic. The local limits reset on restart and do not coordinate multiple workers.
Use one worker. The existing systemd template starts it with:

```sh
/srv/twiggy/venv/bin/uvicorn backend.app:app --host 127.0.0.1 --port 8001 --workers 1 --no-access-log --proxy-headers --forwarded-allow-ips=127.0.0.1
```

Terminate HTTPS at an authorized reverse proxy and preserve streaming responses.
Restrict forwarded headers to the proxy, preserve the public evaluation-token
request shape, and verify restart, backup, TLS, rate limits and SSE on the host.

From the project directory, create a Python 3.12 virtual environment and
install `requirements.lock`. Set `TWIGGY_DEV_DB` to a file under a private
directory owned by the service user.

```sh
python -m tools.migrate
uvicorn backend.app:app --host 127.0.0.1 --port 8001 --workers 1 --no-access-log
```

The migration command records applied additive migrations in
`schema_migrations`. Existing tables and seeded catalog data are retained.
To try the current fixture, give a rehearsal instance a new database path.
Use the database engine's backup API for an existing database. Avoid
replacing the catalog in a database that contains carts or live previews.

Run both synthetic smoke commands in the README against the rehearsal
instance. At HTTPS staging, separately verify that the proxy preserves
Streamable HTTP, flushes chat SSE promptly, and rejects untrusted forwarding
headers. Limit request bodies and set rate limits on signup, login, and
eval issuance. Apply redaction at the proxy and app monitoring layers.
Rehearse with the expected judge request rate before enabling public access.

## PostgreSQL availability and acceptance

The opt-in PostgreSQL adapter supports only a bounded set of application
operations; unsupported operations do not fall back to SQLite. An isolated
PostgreSQL service is required for deployment-specific acceptance. A read-only
connection preflight, using an isolated service configured in libpq, is:

```sh
PGSERVICE=twiggy_test psql -X -v ON_ERROR_STOP=1 -Atc 'SELECT 1'
```

Use a dedicated empty test database and a role limited to that database.
This command tests connectivity only. Follow the bounded capability and
configuration guidance in [the application slice](POSTGRESQL_APPLICATION_V12.md),
and test its opt-in acceptance against a disposable database. Separately
exercise account isolation, owner-scoped restart recovery and concurrent
placements. SQLite lock and migration behavior supplies no PostgreSQL
acceptance evidence.

## Reviewable single-host staging configuration

`deploy/twiggy.service.example` and `deploy/Caddyfile.example` are templates
for a Linux host with one Uvicorn worker and an HTTPS reverse proxy. They have
not been deployed or validated against a staging host. Before using them,
review the service account, private environment file, persistent directory,
DNS name, TLS, firewall, resource limits, edge rate limits and log redaction.
Configure `TWIGGY_DEV_DB` beneath the writable persistent directory and use a
local filesystem whose SQLite locking and durability are verified. An
instance-local ephemeral filesystem loses carts, accounts and recovery records
on replacement. Multi-instance or shared network filesystems require separate
validation and are outside the tested SQLite architecture. Back up and restore
an isolated copy, then exercise restart recovery and concurrent checkout on the
actual volume before accepting staging.

With authorization and a configured HTTPS staging origin, run from a separate
machine:

```sh
python -m tools.mcp_smoke https://STAGING_HOST
```

This creates two eval users and uses the official SDK to test exact `/mcp`
discovery, schemas, unauthenticated rejection and isolated empty carts. It
uses normal TLS certificate validation and keeps bearer tokens out of output.
On an authorized staging simulator, add `--simulated-checkout` to exercise all
eight tools with a fresh eval user. This checks selection against search and
menu, the cart and quote, cross-account denial, idempotent placement, tracking,
and cancellation. Set the `TWIGGY_MCP_SMOKE_CITY`, `TWIGGY_MCP_SMOKE_DIET`,
`TWIGGY_MCP_SMOKE_ALLERGENS` and `TWIGGY_MCP_SMOKE_BUDGET` environment variables
if the defaults do not fit the deployed catalog. For a disposable local
rehearsal, pass `http://127.0.0.1:8001 --allow-loopback-http` as the origin and
transport flag.

Use the browser rehearsal for human approval, signup, chat-driven cart edits,
ordinary and high-value checkout, a lost response, and recovery. See README
for the local Chrome command. Check Host and Origin rejection and SSE delivery
through the actual proxy. The example proxy and service have not been tested
with a real HTTPS deployment.

## Public repository eligibility

Confirm the organizer's brief unlock timestamp and its authoritative time zone.
Confirm the repository creation timestamp from the hosting provider and verify
it is later than the unlock. Confirm public visibility and required access for
judges. Review organizer data sharing terms, secrets, personal data, licenses,
and generated files before publication. Repository creation and publication
require the user's explicit instruction. None of these checks has been verified
in this workspace.

## Authorized staging runbook

The templates target one Linux host with systemd, Caddy, Python 3.12, a private
persistent local filesystem and a single application worker. Select a staging
hostname and verify that the host's filesystem supports SQLite locking and
survives restarts and instance replacement. The examples have not been applied
to a real host. Before external access, configure and test HTTPS, firewall and
edge request limits for signup, login and the eval endpoint. Preserve the
published eval request and avoid a shared evaluator secret.

1. From the reviewed source revision, create `/srv/twiggy/venv` and install
   `requirements.lock`. Copy a reviewed source tree to `/srv/twiggy/current`.
   Create a service-owned `/var/lib/twiggy` with restricted permissions. Install
   the reviewed systemd and Caddy templates only after replacing placeholders.
2. Store configuration in a restricted `/etc/twiggy/twiggy.env`. Set
   `TWIGGY_DEV_DB=/var/lib/twiggy/twiggy.sqlite3`,
   `TWIGGY_MCP_URL=http://127.0.0.1:8001/mcp`, and `TWIGGY_PROVIDER`. For the
   Groq provider select `TWIGGY_PROVIDER=groq`, provide `GROQ_API_KEY`
   through a secret manager and set an account-accessible `GROQ_MODEL`.
   For OpenAI instead select `TWIGGY_PROVIDER=openai` and provide
   `OPENAI_API_KEY` and `OPENAI_MODEL`. No provider fallback is automatic.
   Set `TWIGGY_WEB_HOSTS` and `TWIGGY_MCP_HOSTS` to the actual
   external hostname. Set `TWIGGY_MCP_ORIGINS` to the exact HTTPS origin when
   browser-origin MCP access is required. Review proxy trusted IPs if Caddy is
   not on loopback.
3. Before changing an existing database, from the project directory run:

   ```sh
   python -m tools.sqlite_backup /var/lib/twiggy/twiggy.sqlite3 /var/lib/twiggy/pre-release.sqlite3
   ```

   The destination must not exist. The backup command uses SQLite's backup
   API and verifies integrity. Protect and retain the backup as sensitive data.
   Test restoration to an isolated file, including startup and order recovery.
4. Run `python -m tools.migrate` with the same `TWIGGY_DEV_DB` configuration,
   start the service and proxy, then check `/health` and `/ready`. Expected
   JSON contains `status: ok` and `status: ready` respectively. Confirm the
   service has exactly one worker and can write its persistent volume. Verify
   trusted forwarding produces `Secure`, `HttpOnly`, `SameSite=Strict` cookies.
5. From a separate authorized client, run `python -m tools.mcp_smoke
   https://STAGING_HOST`. Expect its PASS message, without any token output.
   The probe creates two eval users and tests discovery, authentication and
   empty-cart isolation. It does not exercise placement. Separately test the
   browser signup, profile, cart, preview, two-stage high-value approval and
   read-only recovery with disposable staging accounts. Check SSE and MCP
   Streamable HTTP through the actual proxy and verify rejected bad hosts and
   origins. Record the exact deployed revision and test results.

### Linux installation commands for an authorized host

These commands are a staging procedure, not evidence of a deployment. They
assume an authorized Linux host with systemd, Python 3.12, Caddy, DNS pointing
at the host, and a local persistent filesystem mounted at `/var/lib/twiggy`.
Install Python and Caddy through the host's approved package process. Configure
and test request-rate limits for signup, login and evaluation-token issuance
at the authorized edge before allowing untrusted external traffic; the Caddy
example does not provide these limits. Choose the hostname, firewall and TLS
policy for that host. Do not use these steps on an existing deployment without
first following its backup and rollback procedure.

From the reviewed Git checkout on that host, after confirming the intended
commit with `git rev-parse HEAD`, create a fresh staging installation:

```sh
# Run the useradd command only when this service account does not exist.
sudo useradd --system --user-group --home-dir /var/lib/twiggy --shell /usr/sbin/nologin twiggy
sudo install -d -o twiggy -g twiggy -m 0700 /var/lib/twiggy
sudo install -d -o root -g twiggy -m 0750 /etc/twiggy
sudo install -d -o root -g root -m 0755 /srv/twiggy
test ! -e /srv/twiggy/current
sudo install -d -o root -g root -m 0755 /srv/twiggy/current
git archive HEAD | sudo tar -x -C /srv/twiggy/current
sudo python3.12 -m venv /srv/twiggy/venv
sudo /srv/twiggy/venv/bin/python -m pip install -r /srv/twiggy/current/requirements.lock
sudo install -o root -g twiggy -m 0640 /srv/twiggy/current/deploy/twiggy.env.example /etc/twiggy/twiggy.env
sudoedit /etc/twiggy/twiggy.env
sudo install -o root -g root -m 0644 /srv/twiggy/current/deploy/twiggy.service.example /etc/systemd/system/twiggy.service
```

In the private environment file, replace every example hostname with the
actual hostname; configure `TWIGGY_WEB_HOSTS`, `TWIGGY_MCP_HOSTS` and the exact
HTTPS browser origin. Select the provider and model explicitly and put its
credential there only through the host's approved secret-management procedure.
Do not type a credential into chat or a shell command. Ensure the Caddy service
uses the reviewed `deploy/Caddyfile.example` site with that hostname and the
separately tested edge limits, without overwriting unrelated sites. Validate
and start the configured services:

```sh
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl daemon-reload
sudo systemctl enable --now twiggy
sudo systemctl reload caddy
curl --fail --silent --show-error http://127.0.0.1:8001/health
curl --fail --silent --show-error http://127.0.0.1:8001/ready
sudo systemctl restart twiggy
curl --fail --silent --show-error http://127.0.0.1:8001/ready
```

The service runs `tools.migrate` before each start. Check the service logs for
startup errors without printing its environment. Verify an existing disposable
account and cart survive a restart after signing in again; health endpoints
alone do not demonstrate persistence. Before an upgrade, stop writes and run
the SQLite backup command above as the service user, using a new protected
destination on independently retained storage; rehearse restoring an isolated
copy. From a separate client with this project's locked dependencies, run:

```sh
python -m tools.mcp_smoke https://STAGING_HOST
```

Replace `STAGING_HOST` with the actual HTTPS origin. The external check creates
disposable evaluation identities. Test browser/SSE, authentication, secure
cookies, bad-host/origin rejection and full simulated review separately. A
fresh isolated virtual environment avoids importing unrelated system packages;
the lock does not install a WebSocket backend, so HTTP/SSE and MCP success do
not establish WebSocket support.

### Rollback

If the app release fails, stop incoming traffic and stop the app. Preserve a
new SQLite backup of the current database before any rollback. Restore the
previous application revision and its locked dependencies, then start one
worker and repeat the health and MCP checks. The migrations are additive,
but compatibility of an older release with newer schema must be assessed for
the specific versions. Restoring the pre-release database discards writes
made after that backup, including orders and recovery records. Reconcile those
writes first and restore only with explicit authorization. Never assume an
unresolved placement failed merely because an older backup lacks it.

The readiness endpoint opens the existing SQLite file read-only and checks the
catalog, required table names and applied migration ledger. A missing or
unreadable file, table or migration returns HTTP 503 without creating a
replacement. It does not establish writable storage, locking, provider access,
or external MCP interoperability; check those separately. The local release
candidate passed readiness and the SDK smoke over loopback.
The intended hosting filesystem, TLS, reverse proxy and external client
remain acceptance checks for the authorized staging host.

### Staging acceptance sequence

Run from an authorized external machine with the pinned Python dependencies.
Record the release revision, hostname, time, and pass/fail for each step.
Keep credentials and account details out of screenshots and logs.

1. Confirm `curl -fsS https://STAGING_HOST/health` and
   `curl -fsS https://STAGING_HOST/ready` return `ok` and `ready`.
   Confirm one application worker and a durable locking-capable SQLite
   filesystem. Rehearse backup and restore to a separate file.
2. Run `python -m tools.mcp_smoke https://STAGING_HOST`. Expect fresh eval
   tokens, unauthorized rejection, eight tool names and schemas, and
   individually empty carts. This uses standard certificate validation.
3. On a disposable **synthetic** staging catalog where simulated orders are
   authorized, run `python -m tools.mcp_smoke https://STAGING_HOST --simulated-checkout`.
   Expect a fresh user's cart edit to stay isolated. The probe rejects a second
   user's placement and lookup of the first user's confirmation, then verifies
   the owner's placement, read-only lookup, same-order retry, and cancellation.
   The resulting cancelled order is retained for evidence. If a probe loses a
   placement response, inspect the staging records before running a new probe.
4. In a browser, sign up with a disposable account, add items, inspect the total
   and preview, decline it, request a fresh preview, then approve. On the
   synthetic catalog exercise both approval stages above ₹2,000. Verify
   activity and chat SSE through the proxy, the Secure/HttpOnly/SameSite
   cookie flags without copying values, and rejection of untrusted Host and
   Origin. Verify private API and MCP responses carry `Cache-Control: no-store`.
5. On the disposable instance, interrupt the placement response after the server
   commits, using browser network interception. Keep the browser profile,
   restart the single application worker, and use **Check outcome**. Expect
   read-only lookup of the original order. Confirm a pending approval created
   before restart cannot be submitted. A missing recovery record is unknown.
6. If a check fails, stop incoming traffic and follow the rollback steps above.
   Preserve current orders and recovery records before moving the application
   revision. A database restore requires reconciliation and authorization.

For direct MCP, a confirmation and an acknowledged total bind a request to the
order state. They do not establish that a human approved it in another host.

Migrations 005 and 006 add current-order diet and unverified-spice tables.
Back up before upgrades. Older application versions do not enforce these new
restrictions; do not roll back to one while active carts contain them. Stop
traffic and reconcile every affected cart and pending preview first. Restoring
an older database can also lose later orders and restrictions. These are SQLite
migrations, not PostgreSQL support.

Migration 007 adds the account-scoped contract-outcome journal. Older binaries
do not respect its mutation reservation, so do not roll back while an attempt
is unresolved. Stop traffic and reconcile pending proposals and current carts
before using an older version. SQLite lock semantics and one shared database
are required; do not infer PostgreSQL or multi-host guarantees.

Contract proposal recovery requires Genie and MCP to use the same SQLite file
and a compatible system clock: expiry is checked under SQLite locking. Verify
this on the chosen host, including delayed writes, restart and persistent
locking. Local tests do not establish this behavior on an external deployment.

Migration 008 adds a persistent database identifier used only to scope the
browser's non-authorizing manual-cart recovery marker. Manual cart recovery
also requires Genie and MCP to share the same locking SQLite database. The
version fence protects earlier versioned UI edits, not unversioned external
clients, and does not establish an individual operation outcome. Before
rolling back to a version without this recovery, stop traffic and reconcile
uncertain carts and previews; an older UI does not honor the marker. Never
restore an old database without reconciling later orders and cart edits.

### Hosting constraint checked for release planning

Render's current official free-tier documentation states that free web services
cannot attach persistent disks and local SQLite files are lost on restart,
redeploy or spin-down. Therefore that free tier cannot meet this project's
persistent SQLite requirement without changing the storage architecture; it is
not selected for this release. Paid disk-backed hosting would need a current
cost review and explicit operator authorization before provisioning. See
https://render.com/docs/free and https://render.com/docs/disks. No hosting has
been provisioned or external HTTPS acceptance performed.

## Operator handover for the Groq configuration

The reviewed example files remain templates; no host, DNS, certificate or
service has been provisioned. On an already authorized Linux host, the operator
must provide a real DNS name, an HTTPS-capable reverse proxy, a persistent
SQLite filesystem with locking, a single application worker and an owner-only
secret source. Use `deploy/twiggy.service.example`, `deploy/Caddyfile.example`
and `deploy/twiggy.env.example` only after replacing the placeholder hostname,
reviewing access and rate limits, and arranging a non-root service account.
For this project's authorized Groq configuration set `TWIGGY_PROVIDER=groq`
and `GROQ_MODEL=openai/gpt-oss-120b`; put `GROQ_API_KEY` in the restricted
service environment or approved secret manager, never in source or shell logs.
Confirm account-specific model access, quota and billing before starting it.

After the operator installs the reviewed templates and provisions the private
persistent directory, these commands check the service and external endpoint:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now twiggy
sudo systemctl status twiggy --no-pager
curl --fail --silent --show-error https://YOUR_AUTHORIZED_HOST/health
curl --fail --silent --show-error https://YOUR_AUTHORIZED_HOST/ready
python -m tools.mcp_smoke https://YOUR_AUTHORIZED_HOST
```

Replace `YOUR_AUTHORIZED_HOST` with the actual authorized DNS name. The final
command checks official SDK discovery, schemas, authentication and isolated
empty carts; it does not exercise every tool. On an explicitly authorized
synthetic staging deployment only, append `--simulated-checkout` to exercise
all eight tools including a simulated order and cancellation. Check restart
persistence separately. Before any database change, use the SQLite backup
command already specified above. The synthetic rollback-cancellation pilot is
not an integrated restoration procedure: do not restore an older production
copy without reconciliation of potentially lost orders and operations.

For local operator acceptance, use `sh tools/operator_groq_pilot.sh HASH` only
after confirming the account's model availability, quota and no-paid-billing
condition and setting `TWIGGY_GROQ_FREE_TIER_CONFIRMED=YES` in the operator
environment. The exact hash is the protected source manifest SHA-256. The
intent-only pilot checks model discovery and stops on provider errors; it is
not a complete live-model acceptance. The local Chrome runner is
`sh tools/operator_browser_acceptance.sh HASH`; it requires Bubblewrap's
network namespace and an operational Chrome sandbox and has no unsafe fallback.
Both write owner-only evidence outside the source tree.

The operator can prepare a bounded live organizer first-turn evaluation with
`tools/operator_organizer_live.sh`. The account holder must first verify the
model's available quota and no-paid-billing condition, export `GROQ_API_KEY`
privately, and choose a pacing interval compatible with that account's current
limits. Set the separately verified checkpoint hash, the authorized organizer
archive path and an integer interval in seconds, then run:

```sh
cd /path/to/verified/twiggy-source
TWIGGY_GROQ_FREE_TIER_CONFIRMED=YES sh tools/operator_organizer_live.sh \
  "$EXPECTED_SOURCE_SHA256" "$ORGANIZER_ARCHIVE" 40 "$PACE_SECONDS"
```

The runner checks the source and runtime, asks the authenticated account's
model-list endpoint about the configured model, uses a fresh private database,
and applies the explicit `listed` availability simulator policy. It stops the
evaluation after a provider or backend failure. The printed evidence directory
is private and can contain organizer-derived data; never publish it. Inspect
the full denominator and each result: a successful process exit is not an
accuracy score, and this first-turn evaluator does not cover all multi-turn
customer workflows. No paid inference or external deployment is implied.

### Sandboxed browser acceptance on a separate Linux VM

The local runner requires Bubblewrap network isolation **and** a working Chrome
sandbox inside that namespace. A root-owned mode-4755 host helper is not enough
when the helper maps to an unprivileged identity inside the namespace. A second
network-disabled container preflight also failed to create Chrome's required
namespace under its existing restrictions. Neither attempt reached the UI.

For a disposable VM, use an operator-provisioned Linux guest with no external
network interface, a non-root operator account, a supported hardware-assisted
virtualization host and a Chrome installation whose sandbox works under the
guest's normal kernel and security policy. Size the guest within the host's
available memory. Transfer only the reviewed source and the verified private
runtime, not organizer data or credentials; preserve their owner-only paths and
verify their recorded manifests on the guest. Install only operator-approved,
verified system packages including Bubblewrap and Node 22 or newer. This is an
unexecuted environment option, not a claim that a VM has been provisioned.

As the guest operator, first run `unshare -Ur true` as a capability check and
verify Chrome's sandboxed startup using the same runner below. A failed check
means selecting a compatible guest policy or environment; do not add Chrome's
`--no-sandbox` flag or disable host protections. With the verified private
runtime in the paths expected by the runner, execute:

```sh
cd /path/to/verified/twiggy-source
test "$(sha256sum source-manifest.sha256 | cut -d ' ' -f 1)" = "$EXPECTED_SOURCE_SHA256"
sha256sum -c source-manifest.sha256 --quiet
sh tools/operator_browser_acceptance.sh "$EXPECTED_SOURCE_SHA256"
```

Set `EXPECTED_SOURCE_SHA256` to the separately supplied checkpoint hash before
running. The runner prints its owner-only evidence path; inspect the results,
screenshots, application errors and sandbox preflight rather than interpreting
process startup as acceptance. Do not connect a VM to production data.

Migration 014 adds a hashed review identity for the read-only Genie approval
retry. Take a verified SQLite backup before upgrading. The retry endpoint never
places an order; it returns an already committed outcome only when the original
session, review identity and approval stage match the retained recovery record.
No record or expired evidence does not prove noncommit. Existing recovery
records without this binding continue to use the existing outcome-check path.
This migration does not solve rollback of the database and its recovery data.

## Organizer evaluation interruption and continuation

The organizer runner records a private atomic results snapshot before each
case is dispatched. `in_progress` means the outcome is unknown and must not be
retried automatically; `not_attempted` means dispatch did not begin. A
provider or backend failure stops the batch. These records are evaluation
observations, not proof that an interrupted transaction did or did not commit.

For a *finalized* prior operator bundle, the optional fifth runner argument
selects only records explicitly marked `not_attempted` or blocked after a
provider failure, with `execution_attempted: false`. The runner checks the
source manifest, archive digest, model identity, case identities and request
fingerprints. It takes an owner-only, one-shot claim on the prior results
snapshot before starting a continuation. If the continuation fails before it
creates a usable finalized result, the old snapshot cannot be claimed again;
inspect and resolve the uncertainty rather than deleting the claim. A missing,
malformed or in-progress record is never inferred to be safe. This protects
against reuse of the same finalized snapshot; it is not a global operation
journal and does not prevent an operator from separately starting an overlapping
fresh run. Do not run overlapping evaluations. Preserve every prior bundle.

After verifying account access, quota and no-paid-billing conditions, use the
same exported credential and source/archive used by the prior batch:

```sh
TWIGGY_GROQ_FREE_TIER_CONFIRMED=YES sh tools/operator_organizer_live.sh \
  "$SOURCE_MANIFEST_SHA256" "$ORGANIZER_ARCHIVE" 40 30 "$FINALIZED_PRIOR_BUNDLE"
```

The case limit applies to explicitly eligible records, and the delay must be
chosen for the account's actual limits. The new bundle is separate; reconcile
its outcomes with all prior bundles without removing failed or uncertain cases
from the denominator. This continuation has local synthetic tests only; no
current-source live organizer evaluation has yet been performed.

### Operator acceptance paths for a portable source copy

The local operator scripts require `TWIGGY_OPERATOR_PYTHON`,
`TWIGGY_OPERATOR_SITE_PACKAGES`, `TWIGGY_OPERATOR_RUNTIME_DIR`, and
`TWIGGY_PRIVATE_EVIDENCE_DIR` to name the operator's previously verified
interpreter, dependency tree, runtime verification bundle, and owner-only
private evidence directory. They verify the source and runtime inventories;
setting a path does not establish integrity. For the Bubblewrap browser runner,
place the interpreter and runtime outside `/tmp`, because the isolated
namespace replaces `/tmp`; the verified site tree is explicitly mounted. The
paths must refer to the actual environment and must not contain credentials.
The portable wrappers and browser namespace have not yet been accepted on a
separate host. Never substitute a less restrictive browser sandbox.

### Optional shared provider estimate admission

`TWIGGY_GROQ_SHARED_TOKEN_LIMIT` and `TWIGGY_OPENAI_SHARED_TOKEN_LIMIT` may be set to positive integers to configure persistent, provider-wide estimated token admission across workflows sharing one SQLite database. Migration `025_provider_shared_budgets.sql` is required. The first successful workflow creation stores the configured limit; later processes enforce the stored limit even if their environment omits it, and conflicting configured values fail closed. Existing provider-attempt history counts toward the stored limit. In-flight attempts retain their estimated input and reserved output; reported usage replaces that reservation. Unknown reported usage blocks further admission for that provider under this policy. There is no automatic reset or unverified force-release mechanism; resolve the underlying evidence before planning operational changes.

This is a lifetime, database-local admission heuristic. Token estimates can differ from provider accounting, and unknown external consumption cannot be inferred from a missing response. It is not a guaranteed provider billing cap, a shared budget across independent databases, or a PostgreSQL application feature. Leave these variables unset to retain the existing per-workflow safeguards on a database where no shared policy has been installed.

### PostgreSQL mapped catalog import (V21)

PostgreSQL has a bounded commerce and Genie integration,
including reviewed, read-only Groq-assisted discovery; general conversational
edits, durable workflow leases and full backend parity remain open. Configure `TWIGGY_POSTGRES_DSN` and
`TWIGGY_POSTGRES_RECOVERY_EPOCH` securely, then import mapped inputs:

```sh
python -m tools.import_postgres_catalog --format json \
  --mapping /path/to/mapping.json --restaurants /path/to/restaurants.json \
  --dishes /path/to/dishes.json --source example-source --availability strict
```

Use `--format csv` with mapped CSV inputs where applicable. Replacing an
existing catalog additionally requires `--expected-source` and
`--expected-revision` matching its current identity. Start the application
with `TWIGGY_CATALOG_SOURCE` set to the imported source. `listed` availability
is an explicitly selected simulator assumption; `strict` retains unknown
availability. Keep credentials and private catalogs out of source control and
logs. Import does not establish external protocol conformance or independent
disaster recovery.
