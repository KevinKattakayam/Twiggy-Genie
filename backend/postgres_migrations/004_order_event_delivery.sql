-- Local, bounded at-least-once projection for the existing simulated order
-- outbox. This is not an external merchant delivery or a recovery reference.
CREATE TABLE IF NOT EXISTS twiggy_app_v1.order_event_delivery_v1 (
 event_id text PRIMARY KEY REFERENCES twiggy_app_v1.order_events(event_id),
 state text NOT NULL CHECK(state IN ('CLAIMED','RETRY','DONE','DEAD')),
 worker_digest text, fence bigint NOT NULL CHECK(fence > 0),
 lease_until double precision, recovery_epoch bigint NOT NULL CHECK(recovery_epoch > 0),
 attempts integer NOT NULL CHECK(attempts > 0), next_attempt double precision NOT NULL DEFAULT 0,
 acknowledged_at double precision,
 CHECK ((state = 'CLAIMED' AND worker_digest IS NOT NULL AND lease_until IS NOT NULL)
     OR (state <> 'CLAIMED' AND worker_digest IS NULL AND lease_until IS NULL))
);
CREATE TABLE IF NOT EXISTS twiggy_app_v1.order_event_projection_v1 (
 event_id text PRIMARY KEY REFERENCES twiggy_app_v1.order_events(event_id),
 order_id text NOT NULL REFERENCES twiggy_app_v1.orders(id),
 sequence integer NOT NULL, kind text NOT NULL,
 recovery_epoch bigint NOT NULL CHECK(recovery_epoch > 0),
 projected_at double precision NOT NULL,
 UNIQUE(order_id, sequence)
);
INSERT INTO twiggy_app_v1.schema_migrations(version) VALUES (4) ON CONFLICT DO NOTHING;
