-- Authoritative SQLite journal for identified quantity changes and removals.
CREATE TABLE IF NOT EXISTS cart_edit_dispatch_v1 (
    user_id INTEGER NOT NULL REFERENCES users(id),
    operation_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    expected_version INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('PREPARED','DISPATCH_PENDING','COMMITTED_PENDING_ACK','COMMITTED','NOT_COMMITTED')),
    recovery_binding TEXT,
    worker_digest TEXT,
    fence INTEGER,
    result_version INTEGER,
    result_quantity INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    CHECK ((worker_digest IS NULL AND fence IS NULL) OR (worker_digest IS NOT NULL AND fence > 0)),
    PRIMARY KEY(user_id,operation_id)
);
CREATE INDEX IF NOT EXISTS cart_edit_pending_v1 ON cart_edit_dispatch_v1(user_id,state);
