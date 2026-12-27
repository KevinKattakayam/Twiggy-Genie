-- Narrow durable authority for reviewed replacement application only.
CREATE TABLE IF NOT EXISTS twiggy_app_v1.replacement_workflow_v1 (
 workflow_id text PRIMARY KEY REFERENCES twiggy_app_v1.reviewed_replacements_v1(proposal_id),
 user_id bigint NOT NULL REFERENCES twiggy_app_v1.users(id),
 session_hash text NOT NULL, token_hash text NOT NULL, recovery_epoch bigint NOT NULL,
 revision bigint NOT NULL DEFAULT 0, fence bigint NOT NULL DEFAULT 0,
 lease_hash text, lease_expires_at double precision,
 deadline double precision NOT NULL,
 state text NOT NULL CHECK(state IN ('ACTIVE','APPLIED','CANCELLED'))
);
INSERT INTO twiggy_app_v1.schema_migrations(version) VALUES (9) ON CONFLICT DO NOTHING;
