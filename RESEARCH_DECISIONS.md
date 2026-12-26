# Consolidated research decisions

> Historical planning snapshot: later feature-preservation requirements and verified evidence supersede its scope cuts, dataset-availability statements and older deployment assumptions. It is not a current completion report.

Reviewed: `Twiggy Genie research and build plan.md`, `Twiggy_Genie_Research_and_Implementation_Blueprint.md`, `Twiggy_Genie_Complete_Deep_Research_and_Enterprise_Blueprint.md`, and `Twiggy Genie MCP Architecture Strategy.pdf`. Their proposals are design input, not independently validated findings.

## Strong common direction

A constraint-first food ordering flow combines: (1) user-scoped diet/allergen/budget constraints applied by backend code, (2) an explainable match and honest no-match alternatives, (3) preview-bound checkout with explicit consent in Genie, and (4) a redacted tool trace. Prioritize the mandatory test contract and reliable behavior over numerous bonus features. Hinglish is a plausible first bonus if verified and time permits; SSE and revalidated usual orders follow core work. Defer group ordering, voice, weather, vector search and multiple services until justified.

## Important conflicts and corrections

- Some reports assert precise MCP protocol/SDK versions, model names, event deadlines and compatibility; these have not been verified here. Confirm against current official sources and real clients, and do not install versions merely because a report names them.
- Reports disagree about whether unsupported allergens can be acknowledged through. The conservative starting position is to block when the system cannot determine a restricted allergen from trustworthy structured metadata, without treating acknowledgement as proof of safety. The actual dataset may demand a more precise policy.
- Reports suggest both anonymous high-value booleans and acknowledged totals. The brief requires asking again above ₹2,000, but exact organizer schemas are not included. Implement documented, server-checked step-up semantics compatible with their published contract when available; a caller-provided flag alone is not evidence of human consent.
- A profile default budget is not automatically a permanent dietary restriction. A request-specific lower budget should apply to the current order; explicit changes need clear UX and tests. Fees cannot be invented.
- Seed data, exact number of restaurants and intents, menu quality, Jain/egg encodings, restaurant schedules, delivery geography and prompt-injection samples were not supplied. No specific value has been validated.
- An MCP preview id indicates that a preview was generated. It cannot prove a human reviewed that preview in an external host. Genie can enforce its own separate approval step; external client consent is a documented trust boundary.
- The research estimates and rankings are hypotheses, not reliable forecasts of delivery effort, uniqueness or competition outcome. Any apparent legal, market or platform claim requires source verification.

## UI direction

Use an approachable Indian food experience with warm neutrals, terracotta accents and a calm chat/cart layout. Show user constraints and honest checks; keep the model/tool trace collapsible and free of sensitive information. Make the sample state clearly distinguishable from real menu information. Support narrow screens, keyboard focus and empty, failure, loading and no-match states during integration. Never use the generated mockup as evidence of implemented functionality.
