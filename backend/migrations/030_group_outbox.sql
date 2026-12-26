-- Local group-order notification delivery. This does not deliver to merchants.
CREATE TABLE group_outbox_delivery_v1 (
 event_id TEXT PRIMARY KEY REFERENCES group_order_outbox_v1(event_id),
 schema_version INTEGER NOT NULL DEFAULT 1 CHECK(schema_version=1),
 state TEXT NOT NULL CHECK(state IN ('CLAIMED','RETRY','DONE','DEAD')),
 owner TEXT, fence INTEGER NOT NULL CHECK(fence>0), lease_until REAL, recovery_binding TEXT NOT NULL,
 attempts INTEGER NOT NULL CHECK(attempts>0), next_attempt REAL NOT NULL,
 acknowledged_at REAL, last_error TEXT
);
CREATE INDEX group_outbox_delivery_due_v1 ON group_outbox_delivery_v1(state,next_attempt,lease_until);
-- This consumer is intentionally in the same database: deduplication is local.
CREATE TABLE group_order_events_v1 (
 event_id TEXT PRIMARY KEY REFERENCES group_order_outbox_v1(event_id),
 order_id TEXT NOT NULL REFERENCES orders(id), kind TEXT NOT NULL CHECK(kind='ORDER_PLACED'),
 schema_version INTEGER NOT NULL CHECK(schema_version=1), recorded_at REAL NOT NULL
);
