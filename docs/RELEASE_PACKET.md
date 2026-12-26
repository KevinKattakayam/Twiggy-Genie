# Staging release packet — review only

The release-status update at the start of `FINAL_RELEASE_READINESS.md`
supersedes historical counts and prerequisites in this packet. The current
candidate has no authorized persistent host, verified live endpoint or
completed publication review; do not treat older browser or live-provider
evidence as acceptance of the current source.

Current status and operator commands supersede older checklist language below:
[final release readiness](FINAL_RELEASE_READINESS.md). The reported 335/335
regression and targeted organizer result do not establish current-revision
browser/connected acceptance or external deployment.

Current evidence and pending acceptance are summarized in
[the historical release-readiness record](FINAL_RELEASE_READINESS.md).
The operator verified 327/327 tests and a complete hybrid flagship: live Groq
intent interpretation followed by deterministic allocation and repair. The
older checklist below predates that evidence; current-revision browser, broad
live safety, organizer live evaluation and external deployment remain pending.

No host has been provisioned or deployed. This packet uses the single-host
SQLite design in [DEPLOYMENT.md](DEPLOYMENT.md), the pinned dependencies and
the templates under `deploy/`. Do not run the deployment steps without an
authorized target and instruction.

## Decisions and evidence needed from the operator

1. Linux host and SSH access method; hostname with DNS pointing at it; who
   controls inbound ports 80/443 and the public TLS certificate.
2. Persistent local filesystem path, capacity, backup destination/retention,
   and evidence that SQLite locks and data survive restart and replacement.
3. Service user, runtime location and private environment-file or secret
   manager path; an explicitly selected provider/model and account access.
   Never put secret values in this packet.
4. An authorized external client location for HTTPS and SDK checks, plus
   judge traffic requirements and a rate-limit policy that keeps the public
   eval-token contract usable by automated judges.
5. Who monitors availability during judging, their authorized monitoring
   location and escalation route; and the release revision and rollback owner.

## Configuration to fill in privately

Use the non-secret starting values in `deploy/twiggy.env.example`, replacing
the hostname and provider selection for the authorized host. Use one worker.
Genie and MCP must share the same durable SQLite file and
compatible clock. Review `/srv/twiggy/current`, `/srv/twiggy/venv`,
`/var/lib/twiggy` and `/etc/twiggy/twiggy.env` against the chosen host.
Required variable names: `TWIGGY_DEV_DB`, `TWIGGY_MCP_URL`, `TWIGGY_PROVIDER`,
`TWIGGY_WEB_HOSTS`, `TWIGGY_MCP_HOSTS`; set `TWIGGY_MCP_ORIGINS` for approved
browser MCP origins. For Groq use `GROQ_API_KEY` and `GROQ_MODEL`; for OpenAI
use `OPENAI_API_KEY` and `OPENAI_MODEL`. No provider fallback is automatic.
The proxy must preserve Host, pass the trusted scheme, stream MCP and SSE,
and avoid logging credentials. Cookies require verified HTTPS and trusted
proxy headers. The examples are untested on the selected host.

## Acceptance sequence after authorization

Follow [the detailed staging sequence](DEPLOYMENT.md#staging-acceptance-sequence):

1. Confirm backups, migration, `/health`, `/ready`, one worker and persistence.
2. From outside the host, use `python -m tools.mcp_smoke https://STAGING_HOST`
   for fresh eval tokens, authentication, exact eight-tool discovery and
   user isolation. Use `--simulated-checkout` only on an authorized disposable
   synthetic catalog; it creates and cancels a persistent simulated order.
3. Exercise browser search, cart, reviewed repair, normal/high-value approval,
   tracking, interrupted-response recovery and restart. Verify secure cookies,
   Host/Origin rejection, SSE and Streamable HTTP through the actual proxy.
   Open `https://STAGING_HOST/` in a browser on the external test machine;
   the existing `tools/browser_smoke.mjs` is restricted to loopback and is
   not an external acceptance command. Use disposable staging identities and
   the manual checks in the detailed sequence.
4. On an authorized external monitor, schedule the non-mutating one-shot check
   `python -m tools.availability_check https://STAGING_HOST`; it exits nonzero
   on failed health/readiness or network/TLS errors, and does not issue tokens.
   Check its exit status at an agreed interval during judging. This does not
   replace the SDK, browser or model checks.
5. Record date, deployed revision, results and limitations. If acceptance fails,
   stop traffic, preserve a new verified backup, and follow the rollback and
   reconciliation procedure. Restoring older data requires separate approval.

## Repository evidence before publication

This workspace is not currently a Git checkout. The user identified
`https://github.com/KevinKattakayam/Twiggy-Genie.git` as the intended private
repository; its contents, creation time, visibility and access have not been
verified here. A safe integration plan is to clone that repository into a
separate sibling directory after access is available, inspect its branch and
history, compare tracked files with this workspace, and copy reviewed changes
only after checking ignored private data and secrets. Preserve both directories
and resolve differences deliberately. Do not initialize Git over this workspace,
replace the existing repository, push, or change visibility without instruction.

Obtain the exact brief-unlock timestamp and authoritative source, the intended
repository URL, hosting-provider creation timestamp and public visibility.
The public [event rules](https://acciojob.com/aiopen/rules) say the brief
unlocks on 21 December and the repository must be fresh after unlock, but do
not provide the exact unlock time on that page. Do not infer creation time
or eligibility from this local folder. Use the [publication scan](SUBMISSION.md)
and verify organizer sharing terms before any publication.

## Remaining release-critical gates (not deployed)

- [ ] Fresh laptop full regression and bounded live repair/full flagship.
- [ ] Confirm authorized host, persistent SQLite volume, backup/restore and one worker.
- [ ] Configure secrets privately; preserve organizer archive and database privacy.
- [ ] Verify HTTPS, health/readiness, external official SDK discovery, auth and isolation.
- [ ] Verify restart persistence, stale approvals, recovery and simulated order behavior.
- [ ] Confirm repository creation time, eligibility, visibility and data-sharing terms with the organizer.
- [ ] Confirm official submission deadline, retained-link period, URLs and demonstration evidence.

The organizer's authoritative timing and repository eligibility, actual host
availability, deployment cost and external interoperability remain unverified.
Do not provision infrastructure, publish or alter visibility without authorization.
