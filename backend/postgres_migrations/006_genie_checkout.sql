-- A durable, owner-scoped fence for a dispatched Genie checkout. The marker
-- stores only confirmation and review hashes; it is not payment authority.
CREATE TABLE IF NOT EXISTS twiggy_app_v1.genie_checkout_v1 (
 user_id bigint PRIMARY KEY REFERENCES twiggy_app_v1.users(id),
 confirmation_hash text NOT NULL REFERENCES twiggy_app_v1.confirmations(token_hash),
 review_hash text NOT NULL,
 session_hash text NOT NULL,
 recovery_epoch bigint NOT NULL CHECK(recovery_epoch>0),
 state text NOT NULL CHECK(state IN ('DISPATCHED','COMMITTED','FENCED')),
 created_at double precision NOT NULL,
 resolved_at double precision
);
INSERT INTO twiggy_app_v1.schema_migrations(version) VALUES (6) ON CONFLICT DO NOTHING;
