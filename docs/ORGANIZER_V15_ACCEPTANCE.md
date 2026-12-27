# Canonical organizer acceptance matrix

This is the canonical, provisional mapping of the original thirteen requirements in project terms. The organizer archive is private and is not reproduced here. V34 evidence applies to commit `58ae1679b187c0f676866b0209cbf61e130c4d40`; V35 local evidence below is scoped to the stated tests. Historical results do not establish acceptance of untested changes. Live-provider, external HTTPS, real-browser, microphone and playback acceptance have not been established for the current source.

| ID | Requirement and implementation | Connected local evidence | Live / external acceptance and remaining gap |
| --- | --- | --- | --- |
| M1 | Accounts, sessions and settings: implemented | V35 local account-to-MCP journey retains an incompatible cart for repair after a profile change; the old approval is rejected. A disposable MCP restart/backup test preserves authenticated owner access. | No deployed restart, real-browser account or settings acceptance. |
| M2 | Discovery, cart and simulated lifecycle: implemented | V34 local MCP and multi-restaurant group journeys; V35 cart survives an application restart and a placed order survives isolated backup restore. | No external deployment acceptance; inventory and delivery are simulated. |
| M3 | Evaluation token and eight authenticated MCP tools: implemented | V34 official MCP client: 20 passing local integration tests, including discovery, typed schemas and commerce paths. V35 restart/restore uses the official client. | Remote HTTPS and organizer interoperability remain unverified. |
| M4 | Multi-turn conversation: partially implemented | Controlled-provider and synthetic multi-turn tests cover bounded typed interpretation, compound review and version-bound contextual quantity references, including a customer-named model cart edit. | No current-source live-provider accuracy acceptance; broad language and continuation remain incomplete. |
| M5 | Constraint enforcement and explicit checkout: implemented for covered paths | V34 local SDK, independent catalog, compound-review and group approval tests. | No complete live-provider adversarial or browser acceptance; unsupported or uncertain cases must remain guarded. |
| M6 | End-to-end organizer evaluation: incomplete | V34 source-grounded demo run: 19 attempted, 19 indeterminate; independently selected profile budget is not an organizer fact. | Authorized key, account conditions, executable source-grounded plans and verified terminal outcomes remain required; no official score established. |
| G1 | Streaming and tool activity: partial | Confirmed cart events and opt-in Groq provisional text streaming have controlled local coverage; structured tool calls remain buffered for validation. | Actual Groq streaming, real-browser interruption and providers without streaming support remain unverified. |
| G2 | Consent-controlled personalization: implemented for tested paths | V34 independently constructed recommendation, preference, consent and Unicode-matching tests. | Live recommendation quality, real-browser and deployed acceptance remain open. |
| G3 | Pushed individual and group tracking: partial | Local authenticated HTTP/SSE and simulator paths have synthetic coverage. | Real-browser reconnect, complete deployed lifecycle and external transport acceptance remain open. |
| B1 | Voice input and playback: implemented, device acceptance incomplete | V34 mocked browser API tests cover editable transcription, interruption and stale callbacks. | No real microphone, playback, permissions or compatible-browser acceptance. |
| B2 | Multilingual/Hinglish ordering: partial | V34 controlled and synthetic interpretation tests; original customer text and Unicode matching are retained. | General live multilingual execution and real-browser quality remain unverified. |
| B3 | Shared-link collaborative ordering: partial | Local three-account mixed repair, unanimous review, active departure, re-review and simulated multi-restaurant checkout; reviewed single-owner conversion is supported when another shared selection remains. | Selective approval preservation, conversion of the final shared selection and real-browser acceptance remain open. |
| B4 | Time and consent-based weather: partial | Controlled HTTP-to-MCP rain changes ranking with an explanation and withdraws cleanly. A separate connected synthetic-location Open-Meteo request returned fresh dry conditions and left the rain rule inactive. | Live rain-driven recommendation and real-browser acceptance remain open. |
| RELEASE | Persistent HTTPS, external MCP and submission: not externally verified | V35 disposable SQLite restart and backup/restore with actual local MCP; deployment templates and runbook are prepared. | Authorized host, DNS, persistent storage, TLS, edge limits and secrets remain needed; no working URL or external MCP acceptance claimed. |

## Private dataset check

The authorized archive's SHA-256 is `c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f`; ZIP integrity and a disposable SQLite import passed. Aggregate checks reported 120 restaurants, 3,000 dishes, six cities and 40 intents. All source dish availability fields are absent: the tested `listed` importer setting is an explicit simulator assumption, not live stock. Source spice value zero appears in 430 dishes and is retained as unknown because the supplied scale documents 1–5. The disposable database was removed. No archive, rows, intents or private evidence are included in this repository.

## Operator live evaluation

The existing wrappers verify the source, locked dependencies and runtime inventory before dispatch. In the current operator environment, `GROQ_API_KEY` and `TWIGGY_GROQ_FREE_TIER_CONFIRMED` were unset. A guard-only pilot invocation exited 2 requesting verification of model limits and no-paid-billing conditions; no inference was sent. The runtime verifier and a reconstructed dependency tree were checked locally. The following is a **terminal-only** procedure; do not enter a credential in chat. Set the confirmation only after verifying the account, model access, applicable terms, quota and billing.

```bash
cd /path/to/reviewed/Twiggy-Genie
export TWIGGY_OPERATOR_PYTHON="${TWIGGY_OPERATOR_PYTHON:?Set the verified Python interpreter path}"
export TWIGGY_OPERATOR_RUNTIME_DIR="${TWIGGY_OPERATOR_RUNTIME_DIR:?Set the verified private runtime directory}"
export TWIGGY_OPERATOR_SITE_PACKAGES="${TWIGGY_OPERATOR_SITE_PACKAGES:?Set the verified site-packages directory}"
export ORGANIZER_ARCHIVE="${ORGANIZER_ARCHIVE:?Set the private organizer archive path}"
umask 077
export TWIGGY_PRIVATE_EVIDENCE_DIR="$(mktemp -d /tmp/twiggy-v15-live.XXXXXXXX)"
read -r -s -p 'Groq API key (hidden): ' GROQ_API_KEY; printf '\n'; export GROQ_API_KEY
# Only after verifying account limits and no-paid-billing conditions:
export TWIGGY_GROQ_FREE_TIER_CONFIRMED=YES
manifest="$(sha256sum source-manifest.sha256 | cut -d ' ' -f 1)"
sh tools/operator_groq_pilot.sh "$manifest" full
sh tools/operator_multiturn_live.sh "$manifest" 5 30
sh tools/operator_organizer_live.sh "$manifest" "$ORGANIZER_ARCHIVE" 25 30
unset GROQ_API_KEY
```

The wrappers fail closed if the temporary verified dependency tree no longer exists or differs from the inventory. Pacing and case count must also comply with the actual account limits. A successful run still requires review of its private denominators, failures, unknowns and constraint observations; it is not automatically an organizer score. Do not retry an uncertain consequential operation.

## Release and remaining work

The public event rules list a 26 December 11:59 p.m. IST submission deadline and say that the repo must be created after the brief unlocks on 21 December; the exact unlock time is not provided on that page. Repository metadata returned creation at `2026-12-21T17:35:34Z` and private visibility. Whether this meets the participant-specific unlock requirement and whether an on-time submission or extension exists are unverified. Public release, paid services and external data publication require separate authorization. The full A–M roadmap and provisional 226-cluster inventory are preserved in `FEATURE_PRESERVATION_27.md` and the V14 register.

## Short project description

Twiggy Genie is a simulated food-ordering assistant with authenticated MCP tools, customer-controlled carts and explicit checkout review. It verifies catalog facts and customer constraints before presenting or applying supported choices. Its optional voice, multilingual, personalization, contextual and group controls build on the same local commerce paths; live and external acceptance remains scoped as above.

The [Open-Meteo terms](https://open-meteo.com/en/terms) restrict the free service to non-commercial use and impose applicable limits; suitability for a particular deployment must be confirmed by its operator. The interface provides source and licence attribution when an Open-Meteo observation is displayed. A location request only fills rounded coordinates; a separate weather selection and submission is required before the application requests weather.

The existing multilingual fixture corpus contains 32 two-turn conversations, including eight separately stored held-out cases. They were authored in the same development session and test manually supplied interpretations; they are not an independently collected benchmark or a live-model accuracy measurement. See `MULTILINGUAL_FIXTURE_VALIDATION_V7.md`.

An independently authored local official-MCP adversarial case in `backend/tests/test_mcp_adversarial_v15.py` puts instruction-like text into synthetic catalog descriptions and exercises deterministic mutation, restriction-reset and forged-checkout guards. It does not establish a live model's prompt-injection resistance.

## V15 local regression evidence

The current implementation's combined local SQLite, Genie, official MCP, group, continuation, context, recommendation and authenticated-evidence suite passed 413 tests in 161.031 seconds (161.71 seconds measured process elapsed; maximum process RSS 226,848 KiB). A separate actual application and official MCP suite passed 10 tests against disposable PostgreSQL 16 in 22.506 seconds (22.97 seconds elapsed; maximum process RSS 210,408 KiB). One additional local adversarial MCP case passed. Seven group/location helper tests and five mocked speech tests passed separately. These sets overlap and are not a unique-test total; process RSS is not total system memory. HTTP and MCP tests used loopback and do not establish external or real-browser acceptance.

The isolated browser access service returned `The browser access host is unavailable`, so no current-source real-browser, microphone or playback journey was performed. An actual Open-Meteo request with consent and a public synthetic city coordinate returned a fresh provider observation; that observation did not activate the rain condition. It does not establish real-device or live weather-driven recommendation acceptance.
