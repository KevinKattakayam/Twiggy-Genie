-- Current-order restrictions are stored with the cart and revision, so policy
-- changes, mutations and approvals remain in one PostgreSQL transaction.
ALTER TABLE twiggy_app_v1.carts ADD COLUMN IF NOT EXISTS constraints jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE twiggy_app_v1.users ADD COLUMN IF NOT EXISTS profile_revision bigint NOT NULL DEFAULT 0;
INSERT INTO twiggy_app_v1.schema_migrations(version) VALUES (3) ON CONFLICT DO NOTHING;
