-- Preserve historical checkout references when an active selection is removed.
-- Rebuild both sides of the foreign key in one migration transaction.
CREATE TABLE group_fractional_selections_v21 (
 selection_id TEXT PRIMARY KEY,
 group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 review_id TEXT NOT NULL UNIQUE REFERENCES group_shared_reviews_v1(review_id),
 group_revision INTEGER NOT NULL,
 quote_json TEXT NOT NULL,
 created_at REAL NOT NULL,
 active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
);
INSERT INTO group_fractional_selections_v21(selection_id,group_id,review_id,group_revision,quote_json,created_at)
 SELECT selection_id,group_id,review_id,group_revision,quote_json,created_at FROM group_fractional_selections_v1;
CREATE TABLE group_fractional_checkouts_v21 (
 checkout_id TEXT PRIMARY KEY,
 group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 selection_id TEXT NOT NULL REFERENCES group_fractional_selections_v21(selection_id),
 host_user_id INTEGER NOT NULL REFERENCES users(id), group_revision INTEGER NOT NULL,
 snapshot TEXT NOT NULL, evidence TEXT NOT NULL, evidence_sha256 TEXT NOT NULL,
 recovery_binding TEXT NOT NULL, session_digest TEXT NOT NULL, bearer_digest TEXT NOT NULL,
 confirmation_hash TEXT NOT NULL UNIQUE REFERENCES confirmations(token_hash),
 state TEXT NOT NULL CHECK(state IN ('REVIEW','HIGH_VALUE','COMMITTED','FENCED')),
 expires_at REAL NOT NULL, order_id TEXT UNIQUE REFERENCES orders(id), created_at REAL NOT NULL
);
INSERT INTO group_fractional_checkouts_v21 SELECT * FROM group_fractional_checkouts_v1;
DROP TABLE group_fractional_checkouts_v1;
DROP TABLE group_fractional_selections_v1;
ALTER TABLE group_fractional_selections_v21 RENAME TO group_fractional_selections_v1;
ALTER TABLE group_fractional_checkouts_v21 RENAME TO group_fractional_checkouts_v1;
CREATE UNIQUE INDEX group_fractional_active_v21 ON group_fractional_selections_v1(group_id) WHERE active=1;
CREATE INDEX group_fractional_checkout_group_v1 ON group_fractional_checkouts_v1(group_id,created_at);
