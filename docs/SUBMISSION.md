# Submission evidence and publication review

The current submission checklist, official dates, publication manifest and
evidence distinctions are in [final release readiness](FINAL_RELEASE_READINESS.md).
The public rules specify a repository, live link and three lines; confirm the
participant-specific brief and judge access before publication.

For historical operator results and outstanding release gates, see
[the historical release-readiness record](FINAL_RELEASE_READINESS.md). The table
and historical descriptions below are earlier checkpoints, not current totals.

| Gate | Status |
| --- | --- |
| Local SDK and SQLite | Official SDK over loopback HTTP. Latest full SQLite regression passed 166 tests, including scoped budget follow-ups, read-only continuation, concurrent checkout, recovery and independent whole-order/per-dish budgets. |
| Local Genie and browser | Synthetic catalog and deterministic provider. Chrome desktop and mobile cover approval and lost-response recovery. The browser checked proposal reviews and a controlled simulated status transition across an isolated server restart and sign-in. It did not observe every lifecycle state. |
| Real model | Operator reported live Groq synthetic cases including a successful safe swap, a declined peanut-conflicting swap without a cart update attempt, and one multi-item ambiguity pass. In the ambiguity case, two eligible items were verified, Genie asked which dish or dishes, and the cart was unchanged. No provider error appeared. Reported latency was 0.86 seconds with one MCP call, 554 input tokens and 84 output tokens. This does not establish general behavior or official evaluation success. Model ID and cost were not reported. |
| Official data and evaluation | Blocked on organizer catalog, intents, schemas, expected outcomes and sharing terms. |
| External HTTPS MCP | Blocked on an authorized staging origin and durable host storage. See [staging acceptance](DEPLOYMENT.md#staging-acceptance-sequence). |
| Public repository | No Git metadata in this workspace. Creation date and visibility are unverified. |

## Review the files that would be published

Before publication, review the exact staged paths and scan them without printing
matching contents. Run these from the eventual repository root:

```sh
git diff --cached --name-only
git grep --cached -I -l -E 'sk-[A-Za-z0-9_-]{25,}|gsk_[A-Za-z0-9]+|BEGIN ([A-Z]+ )?PRIVATE KEY|AKIA[A-Z0-9]{16}'
git diff --cached --name-only --diff-filter=ACMR | rg -i '(^|/)(node_modules|\.venv|__pycache__|\.env(\.[^/]+)?)($|/)|\.(sqlite3(-wal|-shm|-journal)?|db|log|png|jpe?g)$'
```

No matches is the desired result for secret patterns. Review filename hits
individually, including the approved `.env.example` template and any intended
public assets. These are preliminary scans. Inspect staged content and any
history that would become public for secrets, personal data, organizer files,
and license or sharing restrictions.

Obtain the authoritative brief unlock timestamp with its timezone and source.
Obtain the intended repository URL and hosting metadata for creation time and
public visibility. Compare timestamps on the same time basis and verify judge
access. Record the evidence before reporting eligibility. Publication needs
explicit authorization.

The public [event rules](https://acciojob.com/aiopen/rules) say the Round 2
brief unlocks on 21 December and a fresh repository must be started after
unlock. That page does not give an exact unlock time, and it does not establish
the creation time or visibility of a particular repository. Obtain the
participant-specific authoritative timestamp and hosting evidence before
claiming eligibility.

No-match one-limit reviews and bounded basket/repair reviews are available
through Genie. Application uses the optional `add_to_cart` proposal ID and
SQLite state binding. The no-match review preserves the last tool search's
literal query, cuisine and rating, labels restaurant-name and dish-name
matches, and asks for clarification for search-only
price or ETA filters. The UI supports up to four multi-candidate slots.
Real-data validation remains open.

Quantity-aware no-match reviews support a narrow set of explicit adjacent
counts and show the assumed additional portions. General model interpretation
and broader real-provider acceptance remain unverified.

Recognized model-directed quantity edits are checked against the live MCP cart:
an incremental edit cannot be substituted for an absolute quantity, and an
ambiguous cart target prompts a question. A response naming one item is tied to
the original cart version and expires after five minutes. Recognition is
limited to documented literal forms; a new live-provider acceptance run is
still required to establish its behavior with a real model.

Search evidence is typed and revalidated for alternative reviews. The original
MCP query field remains unclassified. Optional separate literal food and
restaurant name filters are carried through to reviews; model-selected text
must appear in the user request, which does not prove semantic interpretation.
Recognized people-count and spice requests receive a
clarification when the intended mutation or missing menu metadata is unclear.
These checks have mocked-provider and local MCP evidence, not a new live Groq
acceptance run.

An explicit UI budget control and optional MCP constraint operation support
independent whole-order and per-dish limits with SQLite persistence. Shared
commerce revalidates them at mutation, preview and placement. Existing
one-limit alternatives cannot relax the per-dish cap. A bounded deterministic
chat interpreter creates the same review for clearly scoped currency requests.
An immediate scope answer can resolve a five-minute, state-bound amount.
A bounded mixed request saves supported request diet, allergens, ETA and an unverified-spice flag to the current order through MCP after budget approval. Budget and recognized restrictions now commit in the same SQLite proposal transaction. A numeric current-order spice minimum/maximum on the documented 1–5 scale now uses its own state-bound review, persists via migration 009 and is enforced from search through simulated placement. Source zero remains unknown; vague “spicy” requests a numeric clarification. An account-scoped outcome journal supports read-only recovery of an interrupted response; ETA removal uses a state-bound review. Users can review removal of an order-only diet or an individual allergen without changing profile restrictions. Quantity is not automatically added. Unsupported wording needs clarification. General natural-language budget scope and live-model
behavior remain unverified. Migration 004 adds the cap
table; older binaries cannot enforce it and require reconciliation before
rollback.

Desktop and mobile deterministic-provider browser tests exercised chat budget
clarification, combined-limit review, decline and confirmation. Desktop also
rejected a review after a cart change. Both viewports exercised a supported
literal search after approval. No new real-model budget run occurred.

The latest deterministic browser run also checked a combined budget/ETA/allergen request, the separate spice choice and an unknown-ETA result at both 1280×900 and 390×844. This is synthetic evidence, not real-model or organizer-data acceptance.

The latest local Chrome run reviewed an order-only allergen removal and recovered a deliberately dropped response at desktop and mobile sizes. A separate localhost test restarted the app and reauthenticated with a pending contract attempt. These used synthetic data and the deterministic provider.

On 2026-12-22 a fresh private organizer-v1 import was checked with the official MCP SDK: a reviewed current-order spice range persisted, search and menu respected it, unknown spice and a peanut conflict were rejected, and an eligible item passed preview, simulated placement, tracking and cancellation. The organizer Chrome smoke passed the spice review, filtered search, add, preview, and reviewed removal paths at desktop and mobile sizes. Screenshots are under a private `/tmp` directory and must not be published before sharing terms are verified. A route bug that discarded min/max spice bounds between Genie HTTP validation and proposal creation was fixed and covered by a regression test.

The initial 2026-12-22 organizer task-judge count was revised after auditing false positives: generic “would you like” and “cannot verify” fallback text had been counted as a refusal. After implementing structured deterministic routing for three observed request types, a fresh organizer-v1 run with the deterministic provider (not Groq) reported 22/40 passes, 0/40 agent failures, 18/40 indeterminate, 0 blocked/evaluator errors and 0/22 measured policy violations. This is diagnostic evidence only, not an official score. See `evals/README.md` for the evaluation approach and limitations.

A bounded explicit chat request can open a review to remove one order-only diet or allergen restriction. The review still requires the explicit UI action, and profile restrictions remain in force. Model understanding of broader wording remains unverified. The local Groq operator procedure is `python -m tools.groq_contract_check --url <loopback-origin>`; it is not a live-model result until run with a working configured provider.

The latest synthetic Genie HTTP evaluation passed 16/16 cases with 0/16 recorded violations, averaging 4.25 chat MCP calls and 0.731 seconds per scenario; the direct-MCP evaluation passed 8/8 with 0/8 recorded violations. The Groq operator procedure was rehearsed only with the deterministic provider.

An earlier operator-reported Groq quantity turn left the synthetic cart at one item, with no recorded tool outcome or assistant text. A subsequent operator-reported live synthetic contract check changed quantity from one to two, asked for clarification on an ambiguous quantity, and blocked a conflicting item under the profile peanut restriction after the order-only exclusion was removed. No order was placed. The quantity turn included a rejected model-selected cart call followed by a successful one; the ambiguous turn included a rejected model-selected cart call before the question. The recorded trace does not establish the rejection reasons or whether the rejected calls reached MCP. Quantity and ambiguity were model-driven; the reviews were application-controlled and the conflict was checked directly. Model ID and cost were not independently reported. New proactive clarification and redacted diagnostics require a separate live-provider rerun; this is not an official evaluation.
