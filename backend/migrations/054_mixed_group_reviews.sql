-- A mixed review binds personal and shared changes to one participant consent.
CREATE TABLE group_mixed_reviews_v1 (
 review_id TEXT PRIMARY KEY,
 group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 host_user_id INTEGER NOT NULL REFERENCES users(id),
 group_revision INTEGER NOT NULL,
 payload TEXT NOT NULL,
 payload_sha256 TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('PREPARED','COMMITTED')),
 result_revision INTEGER,
 basket_id TEXT UNIQUE,
 expires_at REAL NOT NULL,
 created_at REAL NOT NULL
);
CREATE INDEX group_mixed_reviews_group_v1 ON group_mixed_reviews_v1(group_id,created_at);
CREATE TABLE group_mixed_approvals_v1 (
 review_id TEXT NOT NULL REFERENCES group_mixed_reviews_v1(review_id),
 member_id TEXT NOT NULL,
 user_id INTEGER NOT NULL REFERENCES users(id),
 selection_revision INTEGER NOT NULL,
 payload_sha256 TEXT NOT NULL,
 approved_at REAL NOT NULL,
 PRIMARY KEY(review_id,member_id),
 UNIQUE(review_id,user_id)
);
