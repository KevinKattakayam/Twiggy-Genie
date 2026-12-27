-- Customer-approved cart replacements, bound to the authoritative snapshot.
CREATE TABLE IF NOT EXISTS twiggy_app_v1.reviewed_replacements_v1 (
 proposal_id text PRIMARY KEY,
 user_id bigint NOT NULL REFERENCES twiggy_app_v1.users(id),
 session_hash text NOT NULL, token_hash text NOT NULL,
 recovery_epoch bigint NOT NULL, catalog_generation text NOT NULL,
 catalog_revision bigint NOT NULL, cart_version bigint NOT NULL,
 profile_hash text NOT NULL, before_items jsonb NOT NULL, after_items jsonb NOT NULL,
 reviewed_snapshot jsonb NOT NULL, expires_at double precision NOT NULL,
 state text NOT NULL CHECK(state IN ('PREPARED','APPLIED','DECLINED')),
 result_version bigint
);
CREATE INDEX IF NOT EXISTS reviewed_replacements_owner_v1 ON twiggy_app_v1.reviewed_replacements_v1(user_id,state,expires_at);
INSERT INTO twiggy_app_v1.schema_migrations(version) VALUES (8) ON CONFLICT DO NOTHING;
