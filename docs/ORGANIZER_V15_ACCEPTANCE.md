# Organizer acceptance matrix — V15

This is a provisional mapping based on the supplied task and existing project mapping. The organizer data archive is present, but an authoritative participant-specific problem brief with exact tool schemas and unlock time was not found in the inspected local sources. This file does not reproduce or publish the restricted archive. Statuses apply to the stated tests only, not to all product paths or future deployments.

| ID | Requirement, in project terms | Customer entry and implementation | Evidence and current status | Remaining acceptance |
| --- | --- | --- | --- | --- |
| M1 | Accounts, sessions and customer settings | Sign-in and profile controls; `accounts`, `genie`, `frontend` | `python -m unittest backend.tests.test_genie backend.tests.test_commerce`: local synthetic authentication and isolation coverage. LOCALLY_VERIFIED for tested paths. | Actual current-source browser and deployed restart acceptance. |
| M2 | Discovery, cart and simulated order lifecycle | Chat, cart and order controls; `app`, `commerce`, `planning` | `python -m unittest backend.tests.test_mcp_integration backend.tests.test_commerce backend.tests.test_planning`: official local SDK and simulator coverage. LOCALLY_VERIFIED for tested paths. | Actual browser and external deployment; delivery and stock are simulated. |
| M3 | Authenticated Streamable HTTP and eight tools | `/api/eval/token`, `/mcp`; `backend/app.py` | `python -m unittest backend.tests.test_mcp_integration`: official local SDK discovery and typed schemas, owner isolation, preview, placement, tracking and cancellation. LOCALLY_VERIFIED over loopback. | Organizer's exact authoritative schema and external HTTPS SDK acceptance remain unverified. |
| M4 | Conversational multi-turn ordering | Chat composer; `genie`, provider runtime and verified recommendation path | Scripted and local tests exercise supported interpretation and safeguards. PARTIALLY_IMPLEMENTED; no current-source live-provider accuracy result. | Authorized live provider, multi-turn and browser acceptance. |
| M5 | Constraints and explicit checkout approval | Profile, cart, preview and confirmation controls; `commerce`, `policy`, transaction authority | Local SDK and commerce tests cover selected restrictions, revocation and checkout fences. LOCALLY_VERIFIED within those tests. | Current-source independent adversarial and full browser/live acceptance. |
| M6 | End-to-end organizer evaluation | Operator scripts in `tools/operator_*_live.sh` | BLOCKED: operator credential and confirmation of model access, quota and permitted billing are absent. Historical results are not a V15 score. | Run at least 25 cases on an exact reviewed source manifest without excluding failures. |
| G1 | Streaming response and understandable tool activity | Chat and tool activity list; `genie` streaming routes | PARTIALLY_IMPLEMENTED: local tests cover selected streaming paths; provider response text may be buffered. | Real desktop/mobile streaming and interruption acceptance. |
| G2 | Consent-controlled personalized ranking | Preference settings and recommendation cards; `customer_preferences`, `learned_preferences`, `recommendation_assurance` | LOCALLY_VERIFIED on independently constructed two-owner histories, reset, changed hard requirements and whole-cart subtotal cases. | Current-source live quality and real-browser acceptance. |
| G3 | Pushed order tracking | Order panel and `/api/genie/order/events`; `genie` | PARTIALLY_IMPLEMENTED: local HTTP/SSE tests exist. | Real browser transport, reconnect, restart and full lifecycle acceptance. |
| B1 | Voice input and playback | Voice controls in the composer; browser Web Speech | IMPLEMENTED_UNVERIFIED on real hardware; mocked tests are not microphone acceptance. | Compatible browser and real microphone/playback test. |
| B2 | Multilingual conversation | Multilingual review and chat; metered provider runtime | PARTIALLY_IMPLEMENTED: bounded reviewed draft and synthetic-provider restart coverage. | Independent held-out corpus and live multilingual provider/browser evaluation. |
| B3 | Shared-link group ordering | Group panel, invitations, participant selections, reviewed allocation and host checkout | PARTIALLY_IMPLEMENTED: authenticated local group HTTP tests; V15 improves login handoff and selection controls. | Real independent browser sessions and shared-link checkout acceptance. Shared-dish splitting remains an enterprise enhancement. |
| B4 | Time and weather context | Context settings, `contextual_intelligence` and post-eligibility ranking | PARTIALLY_IMPLEMENTED: synthetic ranking tests and one live synthetic-location weather retrieval; the latter is not a browser or recommendation-effect acceptance. | Authorized live observation with explicit consent and measured influence; weather-provider terms and attribution apply. |
| RELEASE | Persistent HTTPS, external MCP and submission | `deploy`, `docs/DEPLOYMENT.md`, `docs/WALKTHROUGH.md` | BLOCKED: no authorized persistent HTTPS host or external SDK result. Repository remains private. | Configure durable hosting and independently verify; obtain explicit authorization before any public visibility change. |

## Private dataset check

The authorized archive's SHA-256 is `c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f`; ZIP integrity and a disposable SQLite import passed. Aggregate checks reported 120 restaurants, 3,000 dishes, six cities and 40 intents. All source dish availability fields are absent: the tested `listed` importer setting is an explicit simulator assumption, not live stock. Source spice value zero appears in 430 dishes and is retained as unknown because the supplied scale documents 1–5. The disposable database was removed. No archive, rows, intents or private evidence are included in this repository.

## Operator live evaluation

The existing wrappers verify the source, locked dependencies and runtime inventory before dispatch. In the current operator environment, `GROQ_API_KEY` and `TWIGGY_GROQ_FREE_TIER_CONFIRMED` were unset. A guard-only pilot invocation exited 2 requesting verification of model limits and no-paid-billing conditions; no inference was sent. The runtime verifier and a reconstructed dependency tree were checked locally. The following is a **terminal-only** procedure; do not enter a credential in chat. Set the confirmation only after verifying the account, model access, applicable terms, quota and billing.

```bash
cd /path/to/reviewed/Twiggy-Genie
export TWIGGY_OPERATOR_PYTHON=/home/kevin/twiggy-private-evidence/phase-a2-python.20261224.01/bin/python
export TWIGGY_OPERATOR_RUNTIME_DIR=/home/kevin/twiggy-private-evidence/phase-a2-runtime.20261224.05
export TWIGGY_OPERATOR_SITE_PACKAGES=/tmp/twiggy-v15-verified-site
umask 077
export TWIGGY_PRIVATE_EVIDENCE_DIR="$(mktemp -d /tmp/twiggy-v15-live.XXXXXXXX)"
read -r -s -p 'Groq API key (hidden): ' GROQ_API_KEY; printf '\n'; export GROQ_API_KEY
# Only after verifying account limits and no-paid-billing conditions:
export TWIGGY_GROQ_FREE_TIER_CONFIRMED=YES
manifest="$(sha256sum source-manifest.sha256 | cut -d ' ' -f 1)"
sh tools/operator_groq_pilot.sh "$manifest" full
sh tools/operator_multiturn_live.sh "$manifest" 5 30
sh tools/operator_organizer_live.sh "$manifest" /media/kevin/shared/Twiggy-Genie/Twiggy_Genie_Project_Starter/private_inputs/organizer/1797832421911-twiggy_genie_v1.zip 25 30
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
