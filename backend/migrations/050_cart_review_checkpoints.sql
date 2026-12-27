-- Non-authorizing review intent only; no checkout or mutation authority survives.
CREATE TABLE cart_review_checkpoints_v1 (
 checkpoint_id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id),
 revision INTEGER NOT NULL CHECK(revision>0), kind TEXT NOT NULL,
 intent_json TEXT NOT NULL, state_hash TEXT NOT NULL, proposal_hash TEXT NOT NULL,
 recovery_epoch INTEGER, workflow_id TEXT, created_at REAL NOT NULL,
 expires_at REAL NOT NULL, closed INTEGER NOT NULL DEFAULT 0 CHECK(closed IN (0,1))
);
CREATE INDEX cart_review_checkpoints_owner_v1 ON cart_review_checkpoints_v1(owner_id,expires_at);
