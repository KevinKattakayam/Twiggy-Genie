-- Extend the existing workflow lease journal to identified Genie cart edits.
-- Reviewed workflows retain their proposal foreign key and identity invariant.
ALTER TABLE twiggy_app_v1.replacement_workflow_v1 ADD COLUMN IF NOT EXISTS operation_kind text NOT NULL DEFAULT 'review';
ALTER TABLE twiggy_app_v1.replacement_workflow_v1 ADD COLUMN IF NOT EXISTS request_hash text;
ALTER TABLE twiggy_app_v1.replacement_workflow_v1 ADD COLUMN IF NOT EXISTS proposal_id text REFERENCES twiggy_app_v1.reviewed_replacements_v1(proposal_id);
UPDATE twiggy_app_v1.replacement_workflow_v1 SET proposal_id=workflow_id WHERE operation_kind='review' AND proposal_id IS NULL;
ALTER TABLE twiggy_app_v1.replacement_workflow_v1 DROP CONSTRAINT IF EXISTS replacement_workflow_v1_workflow_id_fkey;
DO $$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='replacement_workflow_proposal_identity_v1' AND conrelid='twiggy_app_v1.replacement_workflow_v1'::regclass) THEN
  ALTER TABLE twiggy_app_v1.replacement_workflow_v1 ADD CONSTRAINT replacement_workflow_proposal_identity_v1
   CHECK ((operation_kind='review' AND proposal_id IS NOT NULL AND proposal_id=workflow_id)
       OR (operation_kind<>'review' AND proposal_id IS NULL));
 END IF;
END $$;
INSERT INTO twiggy_app_v1.schema_migrations(version) VALUES (12) ON CONFLICT DO NOTHING;
