-- Local simulated order lifecycle only. Every event is committed with its order.
CREATE TABLE order_lifecycle_outbox_v1 (
 event_id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
 user_id INTEGER NOT NULL REFERENCES users(id), sequence INTEGER NOT NULL CHECK(sequence IN (1,2)),
 kind TEXT NOT NULL CHECK(kind IN ('PLACED','CANCELLED')),
 schema_version INTEGER NOT NULL CHECK(schema_version=1), created_at REAL NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('PENDING','CLAIMED','RETRY','DONE','DEAD')),
 worker TEXT, fence INTEGER NOT NULL DEFAULT 0 CHECK(fence>=0), lease_until REAL,
 recovery_binding TEXT, attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0),
 next_attempt REAL NOT NULL DEFAULT 0, acknowledged_at REAL, last_error TEXT,
 UNIQUE(order_id,sequence), CHECK((sequence=1 AND kind='PLACED') OR (sequence=2 AND kind='CANCELLED'))
);
CREATE INDEX order_lifecycle_due_v1 ON order_lifecycle_outbox_v1(state,next_attempt,lease_until,created_at);
CREATE TABLE order_lifecycle_events_v1 (
 event_id TEXT PRIMARY KEY REFERENCES order_lifecycle_outbox_v1(event_id),
 order_id TEXT NOT NULL REFERENCES orders(id), sequence INTEGER NOT NULL,
 kind TEXT NOT NULL, schema_version INTEGER NOT NULL, recorded_at REAL NOT NULL,
 UNIQUE(order_id,sequence)
);
CREATE TABLE order_lifecycle_projection_v1 (
 order_id TEXT PRIMARY KEY REFERENCES orders(id), last_sequence INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('PLACED','CANCELLED')), updated_at REAL NOT NULL
);
-- Existing orders are observed facts; backfilling emits local records only.
INSERT INTO order_lifecycle_outbox_v1(event_id,order_id,user_id,sequence,kind,schema_version,created_at,state)
 SELECT lower(hex(randomblob(16))),id,user_id,1,'PLACED',1,placed_at,'PENDING' FROM orders;
INSERT INTO order_lifecycle_outbox_v1(event_id,order_id,user_id,sequence,kind,schema_version,created_at,state)
 SELECT lower(hex(randomblob(16))),id,user_id,2,'CANCELLED',1,cancelled_at,'PENDING' FROM orders WHERE cancelled_at IS NOT NULL;
CREATE TRIGGER order_lifecycle_placed_v1 AFTER INSERT ON orders BEGIN
 INSERT INTO order_lifecycle_outbox_v1(event_id,order_id,user_id,sequence,kind,schema_version,created_at,state)
 VALUES(lower(hex(randomblob(16))),NEW.id,NEW.user_id,1,'PLACED',1,NEW.placed_at,'PENDING');
END;
CREATE TRIGGER order_lifecycle_cancelled_v1 AFTER UPDATE OF cancelled_at ON orders
 WHEN OLD.cancelled_at IS NULL AND NEW.cancelled_at IS NOT NULL BEGIN
 INSERT INTO order_lifecycle_outbox_v1(event_id,order_id,user_id,sequence,kind,schema_version,created_at,state)
 VALUES(lower(hex(randomblob(16))),NEW.id,NEW.user_id,2,'CANCELLED',1,NEW.cancelled_at,'PENDING');
END;
