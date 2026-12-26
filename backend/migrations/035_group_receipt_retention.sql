-- Minimal retirement markers prevent regeneration of a deleted private receipt.
-- They do not contain the captured policies, catalog facts, or payload digest.
CREATE TABLE group_receipt_retirements_v1 (
 receipt_id TEXT PRIMARY KEY,
 group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 event_type TEXT NOT NULL,
 operation_ref TEXT NOT NULL,
 retired_at REAL NOT NULL,
 reason TEXT NOT NULL CHECK(reason IN ('PARTICIPANT_REQUEST','RETENTION_EXPIRED')),
 requested_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
 UNIQUE(group_id,event_type,operation_ref)
);
CREATE INDEX group_receipt_retention_v1 ON group_decision_receipts_v1(created_at,receipt_id);
