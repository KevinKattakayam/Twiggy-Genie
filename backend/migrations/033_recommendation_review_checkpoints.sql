-- Owner-scoped, non-authorizing references to an independently checked review.
CREATE TABLE recommendation_review_checkpoints_v1 (
 request_id TEXT PRIMARY KEY REFERENCES request_checkpoints_v1(request_id) ON DELETE CASCADE,
 owner_id INTEGER NOT NULL REFERENCES users(id),
 request_revision INTEGER NOT NULL CHECK(request_revision>=1),
 checkpoint_revision INTEGER NOT NULL CHECK(checkpoint_revision>=1),
 review_revision INTEGER NOT NULL CHECK(review_revision>=1),
 candidates TEXT NOT NULL,
 state_fingerprint TEXT NOT NULL,
 intent_revision INTEGER NOT NULL,
 catalog_generation TEXT NOT NULL,
 catalog_revision INTEGER NOT NULL,
 recovery_epoch INTEGER,
 expires_at REAL NOT NULL,
 created_at REAL NOT NULL
);
CREATE INDEX recommendation_review_owner_v1 ON recommendation_review_checkpoints_v1(owner_id,expires_at);
