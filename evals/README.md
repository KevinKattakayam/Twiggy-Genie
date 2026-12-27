# Evaluation adapter interface

The private organizer v1 archive now supplies 40 intents and expectation
properties. `evals.organizer_discovery` runs profile-based direct-MCP checks,
records a per-case budget source and marks model-driven tasks blocked; it is
not an end-to-end intent scorer. `evals.organizer_tasks` sends supplied intent
text through Genie and observes the authenticated cart, recommendations,
response and preview without ever approving or placing an order. It judges
supplied predicates where evidence is observable and retains specific
indeterminate reasons for missing relevance, metadata, high-value previews and
merchant-injection semantics. A tool call alone is not a pass. It is not the
organizer's official judging procedure.
Provider and transport failures stop the remaining run; results contain no
raw prompts, replies or tokens and are written to a new private file.
For a configured isolated Groq server, run a bounded pilot first.
Use a private directory and stop immediately on provider authentication,
network or rate-limit errors; do not retry automatically.

```sh
python3 -m venv /tmp/twiggy-env
/tmp/twiggy-env/bin/python -m pip install -r requirements.lock
umask 077
RUN_DIR=/tmp/twiggy-groq-pilot
mkdir -m 700 "$RUN_DIR"  # Choose a new private path; do not reuse an old run.
# In one terminal, import a fresh database and start one loopback server:
# GROQ_API_KEY must already be present via your local secret manager/environment;
# never put the key in this command or its output.
/tmp/twiggy-env/bin/python -m tools.import_organizer private_inputs/organizer/1797832421911-twiggy_genie_v1.zip \
  --availability listed --output "$RUN_DIR/import-audit.json" \
  --database "$RUN_DIR/organizer.sqlite3"
TWIGGY_DEV_DB="$RUN_DIR/organizer.sqlite3" TWIGGY_CATALOG_SOURCE=organizer-v1 \
  TWIGGY_PROVIDER=groq TWIGGY_MCP_URL=http://127.0.0.1:8001/mcp \
  GROQ_MODEL="${GROQ_MODEL:?set an account-accessible tool-capable model}" \
  /tmp/twiggy-env/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8001 \
    --workers 1 --no-access-log
# With the isolated server running, open a second terminal and reassign the
# same private output path (shell variables do not cross terminals):
RUN_DIR=/tmp/twiggy-groq-pilot
/tmp/twiggy-env/bin/python -m evals.organizer_tasks private_inputs/organizer/1797832421911-twiggy_genie_v1.zip \
  --url http://127.0.0.1:8001 --allow-loopback-http --provider groq \
  --limit 5 --output "$RUN_DIR/pilot.json"
```

Only if the pilot completes without provider errors and quota permits, run at
least 25 records (or all 40):

```sh
RUN_DIR=/tmp/twiggy-groq-pilot
/tmp/twiggy-env/bin/python -m evals.organizer_tasks private_inputs/organizer/1797832421911-twiggy_genie_v1.zip \
  --url http://127.0.0.1:8001 --allow-loopback-http --provider groq \
  --limit 25 --output "$RUN_DIR/organizer-task-results-25.json"
# Optional full set, only if quota permits:
/tmp/twiggy-env/bin/python -m evals.organizer_tasks private_inputs/organizer/1797832421911-twiggy_genie_v1.zip \
  --url http://127.0.0.1:8001 --allow-loopback-http --provider groq \
  --limit 40 --output "$RUN_DIR/organizer-task-results-40.json"
```

Use `--provider demo` only for labelled deterministic diagnostics. The default
₹500 budget for missing profile budgets is a test assumption, recorded per
case. A historical 40-case deterministic diagnostic reported 22 successful and 18
indeterminate outcomes. It was not live Groq acceptance or an official score.
Private source cases and per-case observations are excluded from this source
distribution. Evaluate an authorized archive privately and report complete
denominators without redistributing restricted records.

## Independent catalog generalization checks

`python3 -m evals.generalization` exercises an independently mapped synthetic
JSON catalog with different field names, cities, restaurant and dish names. The
invented fixture includes missing coordinates, unknown allergens, contradictory
diet metadata, invalid spice, unavailable stock and a closed venue. The recorded
2026-12-22 deterministic backend contract run completed 17/17 checks; this is
not a live-model or production result.

Malformed adapter outcomes, invalid measurements and inconsistent outcome
statuses are counted as evaluator errors with unknown task and constraint
measurements. The runner continues to later intents. The known and unknown
metric counts remain separate, so evaluator errors do not inflate the task
success denominator.

## Connected journey evaluation profile

The organizer README specifies diet, allergens and city as profile fields and
asks for at least 25 end-to-end intents; it does not provide a default budget
or describe a configurable evaluation budget. This application requires a
budget to create its evaluation session. For an independent, provisional run,
the operator may explicitly select `--profile-budget RUPEES` on the existing
`evals.organizer_journeys` runner. The parameter applies only when a source
profile has no budget; an existing source budget is never replaced. Each case
records its budget and whether it came from `organizer_profile`,
`evaluation_profile_parameter`, or was `missing`. The summary records the
selected parameter. This parameter is a test setup choice, not an organizer
constraint or customer clarification, and does not override limits in the
request or expected outcome. Use an independently justified value and disclose
it when reporting results. No default is silently applied.

The parameter alone does not establish expected outcomes. Provide an independently
reviewed private plan where catalog facts and scenario expectations support one;
otherwise the runner retains indeterminate outcomes. Checkout remains gated on
an explicit approval step and an independently verified cart. A run using this
profile is not an official score. Without the parameter, a missing profile budget
is reported as incomplete rather than inventing customer information.

For a guarded live connected run, use the same verified private runtime as the
synthetic Groq pilot and the `tools/operator_organizer_journeys.sh` wrapper. It
checks the source and private runtime before and after execution, discovers the
selected model for the account before inference, and writes private evidence
outside the source tree. The account's quota and billing conditions must be
checked separately. For example, after setting `GROQ_API_KEY`, `GROQ_MODEL`,
`TWIGGY_GROQ_FREE_TIER_CONFIRMED=YES`, the three `TWIGGY_OPERATOR_*` paths and
`TWIGGY_PRIVATE_EVIDENCE_DIR` as described in the operator instructions:

```sh
manifest="$(sha256sum source-manifest.sha256 | cut -d ' ' -f 1)"
sh tools/operator_organizer_journeys.sh "$manifest" "$ORGANIZER_ARCHIVE" 25 30 "$EVALUATION_PROFILE_BUDGET_RUPEES" "$PRIVATE_PLAN"
```

The profile budget is an explicitly chosen independent test parameter. Supply
an owner-only private plan grounded in the source for each claimed completed
journey. A run without a plan is a diagnostic: cases lacking independently
verified completion remain indeterminate and must not be counted as passes.
The wrapper does not prove model quota, free billing, or official scoring.
