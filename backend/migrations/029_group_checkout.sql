-- Simulated group checkout, local SQLite transaction; no payment or merchant commitment.
CREATE TABLE group_checkouts_v1 (
 checkout_id TEXT PRIMARY KEY, group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 host_user_id INTEGER NOT NULL REFERENCES users(id), group_revision INTEGER NOT NULL,
 bindings TEXT NOT NULL, account_fingerprint TEXT NOT NULL, slots TEXT NOT NULL,
 assignment TEXT NOT NULL, snapshot TEXT NOT NULL, confirmation_hash TEXT NOT NULL UNIQUE REFERENCES confirmations(token_hash),
 session_digest TEXT NOT NULL, bearer_digest TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('REVIEW','HIGH_VALUE','COMMITTED')),
 expires_at REAL NOT NULL, order_id TEXT UNIQUE REFERENCES orders(id), created_at REAL NOT NULL
);
CREATE INDEX group_checkouts_group_v1 ON group_checkouts_v1(group_id,created_at);
CREATE TABLE group_order_members_v1 (
 order_id TEXT NOT NULL REFERENCES orders(id), group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 user_id INTEGER NOT NULL REFERENCES users(id), PRIMARY KEY(order_id,user_id)
);
CREATE TABLE group_order_outbox_v1 (
 event_id TEXT PRIMARY KEY, order_id TEXT NOT NULL UNIQUE REFERENCES orders(id),
 state TEXT NOT NULL CHECK(state IN ('PENDING','DONE')), created_at REAL NOT NULL
);
