# Bounded scoped reconciliation acceptance

The protected synthetic HTTP/MCP/SQLite runs for revisions .06 and .07 completed with `PARTIAL_PASS`. Both used the demo provider and independently generated synthetic catalog data. Their evidence manifests were checked against the recorded files; source and runtime post-checks and wrapper/container exits were zero.

| Revision | Source manifest SHA-256 | Connected checks | Runner duration | Process elapsed / maximum RSS |
|---|---|---:|---:|---|
| .06 | `cad4000d6e30e7dfe1a779c3005c7d9748eba32f6ffb9819f6406ceacf66575b` | 10 passed | 6.227 s | 8.42 s / 206736 KiB |
| .07 | `5532b427e8c422a225b6973e081f34287c5e7f1fc12233f3c9ffe8562ecb0975` | 15 passed | 8.705 s | 10.93 s / 207852 KiB |

Revision .07 checked reviewed scoped changes, cart preservation, stale checkout rejection, locked and unaffected selections, distinct verified alternatives, selected approval, stale and cross-account denial, restart recovery, fresh checkout, one persisted simulated order, quantity changes, accepted quantity preservation, reviewed unlocking and replacement, interleaved-session revision fencing, and the eight MCP tools with idempotent checkout retry. The latter retry is a separate synthetic-user MCP check; interleaving is not a parallel mutation test.

Private evidence remains outside the source tree. Neither run establishes browser acceptance, truly parallel mutation safety, unknown-catalog and no-replacement behavior, graph-driven selective invalidation, a production deployment, or general feasibility and optimization guarantees. The later development revision is not independently connected-accepted merely because it descends from these checkpoints.
