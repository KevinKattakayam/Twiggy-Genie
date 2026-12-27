-- Server-captured review intent is not an approval or mutation authority.
ALTER TABLE twiggy_app_v1.reviewed_replacements_v1 ADD COLUMN IF NOT EXISTS review_intent jsonb;
CREATE TABLE IF NOT EXISTS twiggy_app_v1.review_checkpoints_v1 (
 checkpoint_id text PRIMARY KEY,
 user_id bigint NOT NULL REFERENCES twiggy_app_v1.users(id),
 source_proposal_id text NOT NULL REFERENCES twiggy_app_v1.reviewed_replacements_v1(proposal_id),
 kind text NOT NULL CHECK(kind IN ('cart_edit','targeted_repair')),
 intent jsonb NOT NULL, recovery_epoch bigint NOT NULL,
 catalog_generation text NOT NULL, catalog_revision bigint NOT NULL,
 cart_version bigint NOT NULL, profile_hash text NOT NULL,
 revision bigint NOT NULL DEFAULT 1,
 state text NOT NULL CHECK(state IN ('ACTIVE','FENCED','CLOSED')),
 created_at double precision NOT NULL, expires_at double precision NOT NULL
);
CREATE INDEX IF NOT EXISTS review_checkpoints_owner_v1 ON twiggy_app_v1.review_checkpoints_v1(user_id,state,expires_at);
INSERT INTO twiggy_app_v1.schema_migrations(version) VALUES (11) ON CONFLICT DO NOTHING;
