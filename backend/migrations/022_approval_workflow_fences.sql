-- Bind an explicitly reviewed local operation to its server-owned lease.
CREATE TABLE IF NOT EXISTS approval_workflow_fences_v1 (
    user_id INTEGER NOT NULL REFERENCES users(id),
    operation_kind TEXT NOT NULL CHECK(operation_kind IN ('proposal','checkout')),
    operation_hash TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    worker_digest TEXT NOT NULL,
    fence INTEGER NOT NULL CHECK(fence > 0),
    bearer_digest TEXT NOT NULL,
    PRIMARY KEY(user_id,operation_kind,operation_hash)
);
