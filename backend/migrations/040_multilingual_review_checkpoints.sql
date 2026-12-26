-- Reference only: accepted structured requirements live in commerce_requests.
-- No prompts, model output, credentials, or order approvals are stored here.
CREATE TABLE multilingual_review_checkpoints_v1 (
 request_id TEXT PRIMARY KEY REFERENCES request_checkpoints_v1(request_id) ON DELETE CASCADE,
 owner_id INTEGER NOT NULL REFERENCES users(id),
 request_revision INTEGER NOT NULL CHECK(request_revision>=1),
 checkpoint_revision INTEGER NOT NULL CHECK(checkpoint_revision>=1),
 review_revision INTEGER NOT NULL CHECK(review_revision>=1),
 interpretation_workflow_id TEXT NOT NULL,
 created_at REAL NOT NULL,
 expires_at REAL NOT NULL
);
CREATE INDEX multilingual_review_owner_v1 ON multilingual_review_checkpoints_v1(owner_id,expires_at);
