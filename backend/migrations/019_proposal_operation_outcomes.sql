-- Committed evidence is written in the same transaction as proposal application.
-- This database-local journal is not independent disaster-recovery evidence.
CREATE TABLE IF NOT EXISTS proposal_operation_outcomes_v1 (
    user_id INTEGER NOT NULL REFERENCES users(id),
    proposal_hash TEXT NOT NULL,
    original_state_hash TEXT NOT NULL,
    proposal_kind TEXT NOT NULL,
    result_cart_version INTEGER NOT NULL,
    recovery_binding TEXT,
    workflow_id TEXT,
    fencing_token INTEGER,
    committed_at REAL NOT NULL,
    CHECK ((workflow_id IS NULL AND fencing_token IS NULL) OR (workflow_id IS NOT NULL AND fencing_token > 0)),
    PRIMARY KEY(user_id, proposal_hash)
);
