# Cart operation coverage — .35

| Entrypoint | Identity / transaction / fence | Recovery and limit |
| --- | --- | --- |
| Genie identified plain add | Authenticated session; prepares then official MCP; SQLite cart, commit evidence and outbox share transaction; pending owner fence. | Owner HTTP reconciliation; same ID/fingerprint retries. |
| Direct MCP identified plain add | Authenticated bearer; MCP handler prepares and marks dispatch before the SQLite transaction; same owner fence. | Explicit `view_cart` with operation_id and reconcile=true. No claim for a request never received by the server. |
| Legacy unidentified cart edit | Authenticated MCP; SQLite transaction and cart revision checks; blocked by owner pending fence. | Existing cart settlement/review; no durable identity guarantee. |
| Reviewed requirement, allocation or repair application | Existing session review/proposal and SQLite authorization; contract-recovery fence also checks pending cart addition. | Existing review/reconciliation; not a generalized operation journal. |
| Checkout | Existing explicit confirmation and idempotent order record; SQLite fence checks pending cart additions. | Existing confirmation-based recovery, separate from cart journal. |
| Reads | Authenticated owner scope; do not clear pending state unless explicit operation reconciliation is requested. | Model-dispatched view_cart cannot request reconciliation. |

The journal stores at most 1000 records per owner; no safe archival is implemented.
Absence of evidence is UNKNOWN. Direct legacy requests without identities remain
supported, with no claim of pre-receipt durability. This is a bounded SQLite slice,
not general multi-worker or external-merchant transaction assurance.
