-- Bounded direct-MCP simulated commerce; no external merchant effects.
CREATE TABLE IF NOT EXISTS twiggy_app_v1.confirmations (
 token_hash text PRIMARY KEY, user_id bigint NOT NULL REFERENCES twiggy_app_v1.users(id),
 snapshot jsonb NOT NULL, expires_at double precision NOT NULL, consumed boolean NOT NULL DEFAULT false,
 cart_version bigint NOT NULL, catalog_generation text NOT NULL, catalog_revision bigint NOT NULL,
 recovery_epoch bigint NOT NULL
);
CREATE TABLE IF NOT EXISTS twiggy_app_v1.orders (
 id text PRIMARY KEY, user_id bigint NOT NULL REFERENCES twiggy_app_v1.users(id),
 confirmation_hash text NOT NULL UNIQUE REFERENCES twiggy_app_v1.confirmations(token_hash),
 snapshot jsonb NOT NULL, placed_at double precision NOT NULL, cancelled_at double precision,
 recovery_epoch bigint NOT NULL
);
CREATE TABLE IF NOT EXISTS twiggy_app_v1.order_events (
 event_id text PRIMARY KEY, order_id text NOT NULL REFERENCES twiggy_app_v1.orders(id),
 sequence integer NOT NULL CHECK(sequence IN (1,2)), kind text NOT NULL CHECK(kind IN ('PLACED','CANCELLED')),
 created_at double precision NOT NULL, state text NOT NULL DEFAULT 'PENDING',
 UNIQUE(order_id,sequence)
);
INSERT INTO twiggy_app_v1.schema_migrations(version) VALUES (2) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS twiggy_app_v1.cancellation_operations (
 user_id bigint NOT NULL REFERENCES twiggy_app_v1.users(id), operation_id text NOT NULL,
 request_hash text NOT NULL, order_id text NOT NULL REFERENCES twiggy_app_v1.orders(id),
 cancelled_at double precision NOT NULL, recovery_epoch bigint NOT NULL,
 PRIMARY KEY(user_id,operation_id)
);
