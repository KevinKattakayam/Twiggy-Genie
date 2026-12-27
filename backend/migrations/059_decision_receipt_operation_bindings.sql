-- A separate record binds new private receipt facts to their operation.
-- Receipt retirement removes this record along with the captured facts.
CREATE TABLE group_receipt_operation_bindings_v1 (
 group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 event_type TEXT NOT NULL CHECK(event_type IN ('PROPOSAL_APPLIED','CHECKOUT_PREPARED','ORDER_PLACED')),
 operation_ref TEXT NOT NULL,
 receipt_id TEXT NOT NULL UNIQUE,
 facts_sha256 TEXT NOT NULL CHECK(length(facts_sha256)=64),
 PRIMARY KEY(group_id,event_type,operation_ref)
);

-- Reviewed proposals expire independently of committed cart changes.
CREATE TABLE meal_allocation_outcome_evidence_v1 (
 user_id INTEGER NOT NULL,
 proposal_hash TEXT NOT NULL,
 facts_sha256 TEXT NOT NULL CHECK(length(facts_sha256)=64),
 PRIMARY KEY(user_id,proposal_hash),
 FOREIGN KEY(user_id,proposal_hash)
  REFERENCES proposal_operation_outcomes_v1(user_id,proposal_hash) ON DELETE CASCADE
);
CREATE INDEX proposal_operation_outcome_version_v1
 ON proposal_operation_outcomes_v1(user_id,result_cart_version);

CREATE TABLE checkout_decision_evidence_v1 (
 order_id TEXT PRIMARY KEY REFERENCES orders(id),
 user_id INTEGER NOT NULL REFERENCES users(id),
 facts TEXT NOT NULL
);
