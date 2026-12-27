-- Reuse the existing owner/session/fence-bound reviewed operation journal.
ALTER TABLE twiggy_app_v1.reviewed_replacements_v1
 ADD COLUMN IF NOT EXISTS proposal_kind text NOT NULL DEFAULT 'replacement';
INSERT INTO twiggy_app_v1.schema_migrations(version) VALUES (10) ON CONFLICT DO NOTHING;
