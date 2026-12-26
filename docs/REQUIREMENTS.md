> **Historical snapshot:** This requirement map describes an earlier local revision. Some later integrations and evidence have changed; use the current source, feature register and release evidence rather than treating these statuses as current acceptance.

# Requirement and evidence map

Statuses describe the current local implementation, not submission acceptance.
The organizer v1 catalog and 40 intents have been received; detailed judging
rules, exact organizer tool argument schemas and sharing terms remain unknown.
The research files in `folder/` are
proposals; the original concept image is absent, while the static prototype is
available at the project root.

| Requirement | Status | Implementation and limits |
| --- | --- | --- |
| M1 accounts and profile | Connected locally | `backend/accounts.py`, `backend/genie.py`, `frontend/`; SQLite account isolation and sessions have regression coverage. Public deployment controls remain open. |
| M2 commerce | Connected locally; simulator assumptions | `backend/commerce.py`, `backend/policy.py`, `backend/eta.py`; organizer catalog has an opt-in listed-item availability assumption; host persistence is unverified. |
| M3 MCP and eval token | Connected locally; external blocked | `backend/app.py`: `/api/eval/token`, `/mcp` and typed SDK tools. `tools/mcp_smoke.py` exercises local HTTP. Deployed HTTPS interoperability remains unverified. |
| M4 Genie | Connected; partial language coverage | `backend/genie.py`, `frontend/`; authenticated MCP calls, multi-turn guarded edits, search, reviews and cart. Model interpretation is probabilistic; the demo provider is scripted. |
| M5 safety and approvals | Connected locally | `backend/policy.py`, `backend/commerce.py`, `backend/proposals.py`, `backend/contract_recovery.py`; preview-bound simulated placement, separate high-value approval and SQLite recovery. External hosts control their own consent UX. |
| M6 supplied intent evaluation | Partial; real-model run blocked | `evals/organizer_tasks.py` judges supplied predicates from response, cart, preview and source fields when possible; injection semantics remain human review. Latest organizer-v1 `demo` run: 40 attempted, 22 pass, 0 fail, 18 indeterminate, 0 blocked/evaluator errors; 0/22 measured violations. No real-provider run or organizer scoring procedure is available. |

The eight local MCP tools are `search_restaurants`, `get_menu`, `add_to_cart`,
`view_cart`, `preview_order`, `place_order`, `track_order` and `cancel_order`
(`backend/app.py`). Their current argument choices are project decisions,
not verified organizer schemas.

| Product or research idea | Status and boundary |
| --- | --- |
| Connected chat, cart and account UI | Implemented locally for synthetic and organizer catalogs; `frontend/` and browser smoke scripts. |
| Profile and order-only constraints | Implemented and revalidated in shared commerce; missing structured facts fail conservatively. |
| No-match alternatives | Connected, one budget or ETA relaxation at a time; literal matching and state-bound user consent. |
| Bounded basket and repair | Connected via user-reviewed proposals; at most four slots, 20 IDs per slot, 1,000 combinations. Safety remains a hard filter; recorded spice levels can break relevance ties when both are known. The cart repair shortcut uses at most 19 MCP-returned choices plus each original item. A complete search establishes minimum quantity change only inside those choices. |
| Invalid cart price evidence | Current valid catalog listings are shown separately from the unavailable checkout quote; comparisons are against current listings, not an asserted historical price. Missing prices or unverified spice can make a no-match result unknown. |
| Approval and recovery | Connected locally; confirmation and proposal checks run in SQLite transactions. Interrupted manual UI edits use a user-triggered version fence and current-cart observation, not a per-edit outcome journal. Same-browser account recovery survives restart; unversioned external clients and lost temporary sessions remain outside that guarantee. No exactly-once or independent-host claim. |
| Tracking and usual | Owner-scoped simulated SSE and single-item revalidated usual; not real delivery. |
| Native provider token streaming | Deferred; provider responses are buffered then chunked, while tool activity streams as it occurs. |
| Spice | Numeric 1–5 order-only min/max bounds are reviewed, persisted and enforced through search, menu, cart, repair, preview and placement. Zero/missing is unknown. Qualitative “spicy” asks for a numeric clarification; voice, group orders and weather are deferred. |
| PostgreSQL, remote HTTPS, public repo | Blocked/unverified; no PostgreSQL implementation or authorized host or eligible repository evidence. |
