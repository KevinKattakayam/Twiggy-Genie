CREATE TABLE IF NOT EXISTS workflow_leases_v1 (
    workflow_id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL,
    worker_digest TEXT NOT NULL,
    fence INTEGER NOT NULL CHECK(fence > 0),
    expires_at REAL NOT NULL,
    released INTEGER NOT NULL DEFAULT 0 CHECK(released IN (0,1))
);
CREATE TABLE IF NOT EXISTS cart_workflow_fences_v1 (
    user_id INTEGER NOT NULL,
    operation_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    worker_digest TEXT NOT NULL,
    fence INTEGER NOT NULL CHECK(fence > 0),
    PRIMARY KEY(user_id,operation_id)
);
