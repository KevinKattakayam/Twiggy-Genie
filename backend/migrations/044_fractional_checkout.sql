-- Separate fractional checkout: never reinterpret whole-unit group receipts.
CREATE TABLE group_fractional_checkouts_v1 (
 checkout_id TEXT PRIMARY KEY,
 group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 selection_id TEXT NOT NULL REFERENCES group_fractional_selections_v1(selection_id),
 host_user_id INTEGER NOT NULL REFERENCES users(id), group_revision INTEGER NOT NULL,
 snapshot TEXT NOT NULL, evidence TEXT NOT NULL, evidence_sha256 TEXT NOT NULL,
 recovery_binding TEXT NOT NULL, session_digest TEXT NOT NULL, bearer_digest TEXT NOT NULL,
 confirmation_hash TEXT NOT NULL UNIQUE REFERENCES confirmations(token_hash),
 state TEXT NOT NULL CHECK(state IN ('REVIEW','HIGH_VALUE','COMMITTED','FENCED')),
 expires_at REAL NOT NULL, order_id TEXT UNIQUE REFERENCES orders(id), created_at REAL NOT NULL
);
CREATE INDEX group_fractional_checkout_group_v1 ON group_fractional_checkouts_v1(group_id,created_at);
