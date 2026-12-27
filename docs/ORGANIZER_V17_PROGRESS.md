# V17 acceptance progress — incomplete

The participant-specific brief and scoring contract remain unavailable. The
organizer matrix in `ORGANIZER_V15_ACCEPTANCE.md` remains provisional. This
cycle does not claim organizer, live-model, browser, microphone or deployment
acceptance.

## Evaluator building block

`evals/end_to_end_judge.py` classifies independently observed outcome facts
and summarizes available usage and latency without filling missing numbers.
The tests cover correct discovery, no-match and clarification; incorrect
recommendation, quantities and subtotal; unsafe effects; provider, backend and
evaluator errors; ambiguous expectations, interruption and unknown outcome.
It does not collect those facts and is **not** an end-to-end runner. Completing
that runner requires an isolated organizer import, actual Genie and official MCP
execution, independent catalog and effect observations, grounded follow-ups,
explicit approval and crash-safe outcome recovery. The existing first-turn
evaluator remains unchanged.

## Multilingual observation runner

`evals/live_hinglish_v17.py` has six independently authored development and
held-out conversations and sends customer messages to the configured actual
Genie provider. It does not supply model interpretations. It requires a fresh
strict independent synthetic database, a loopback Genie server configured for
Groq, a frozen source manifest, credential presence and explicit no-paid-billing
confirmation. It persists dispatch before each case and stops on uncertainty or
unsafe outcomes. Private observations include assistant responses and synthetic
recommendations, so keep the owner-only output outside the repository. A
clarification stops the conversation rather than inventing an answer. Results
remain indeterminate until independent review; no live run occurred in this
cycle. The six cases do not cover the requested full multilingual scope, and
provider selection does not itself prove inference or tool correctness.
With an already running isolated Groq-backed Genie using that fresh database,
run `python -m evals.live_hinglish_v17 --url http://127.0.0.1:PORT --database
/PRIVATE/catalog.sqlite3 --output /PRIVATE/hinglish.jsonl --pace 30
--expected-manifest-sha256 MANIFEST_SHA256 --confirm-free-tier`; replace the
placeholders with verified local paths, port and source digest. Configure the
operator's credential and no-paid-billing confirmation in the environment as
described in the V15 operator handoff. The tool does not start a server.

## Browser diagnosis

The prior timeout was waiting for Chrome's `DevToolsActivePort`, before
navigation. The instrumented runner now records its current stage, safe DOM
state and a private screenshot when a debugging connection exists, plus bounded
launch failure classification and cleanup status. It detects a browser process
that exits during startup. Application readiness completed before the launch.

On the tested host, Chrome aborted because the setuid sandbox helper appeared
misconfigured inside Bubblewrap. Host `/opt/google/chrome/chrome-sandbox` was
UID 0, GID 0 and mode 4755, but in the isolated namespace it appeared as UID
65534, GID 65534 and mode 4755. A separate minimal isolated launch produced
Chrome's setuid-helper fatal message. No security flags were disabled. Use an
authorized environment where Chrome sandboxing and the isolation configuration
are compatible; do not change this host's security controls just to pass tests.
The actual screenshot, DOM and customer journey cannot exist before Chrome
starts. Zero viewports passed; group, voice, streaming and tracking acceptance
remain open.

## Other gates

On 27 December 2026, consented Open-Meteo retrieval with public rounded
coordinates for Mumbai, Kolkata and Bengaluru returned fresh provider-reported
observations at 04:45 UTC, each with zero precipitation and weather code 2.
These did not activate the rain preference, so no live weather-ranking result
is claimed. Synthetic ranking tests remain separate.

M1–M6, G1–G3, B1–B4 and release retain the individual V15 statuses. No new live
organizer, model-provider, weather-ranking, desktop/mobile, external MCP or
persistent HTTPS outcome was obtained. The enterprise A–M register and the
PostgreSQL implementation remain intact. No temporary evidence is committed.
