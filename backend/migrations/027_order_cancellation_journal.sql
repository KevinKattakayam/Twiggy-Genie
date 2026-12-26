-- Identified, owner-bound simulated order cancellation; local SQLite evidence.
CREATE TABLE IF NOT EXISTS order_cancellation_operations_v1 (
 user_id INTEGER NOT NULL REFERENCES users(id), operation_id TEXT NOT NULL,
 workflow_id TEXT NOT NULL, order_id TEXT NOT NULL, request_hash TEXT NOT NULL,
 recovery_binding TEXT, worker_digest TEXT NOT NULL, fence INTEGER NOT NULL CHECK(fence>0),
 bearer_digest TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('PREPARED','DISPATCH_PENDING','COMMITTED','NOT_COMMITTED')),
 cancelled_at REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
 PRIMARY KEY(user_id,operation_id)
);
CREATE INDEX IF NOT EXISTS order_cancellation_pending_v1 ON order_cancellation_operations_v1(user_id,order_id,state);
