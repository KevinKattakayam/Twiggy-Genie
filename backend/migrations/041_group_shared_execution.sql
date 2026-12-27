-- Reviewed shared-cost proposals. They do not grant checkout authority.
CREATE TABLE group_shared_reviews_v1 (
 review_id TEXT PRIMARY KEY,
 group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 host_user_id INTEGER NOT NULL REFERENCES users(id),
 group_revision INTEGER NOT NULL,
 quote_id TEXT NOT NULL,
 quote_json TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('PREPARED','WITHDRAWN')),
 expires_at REAL NOT NULL,
 created_at REAL NOT NULL
);
CREATE INDEX group_shared_reviews_group_v1 ON group_shared_reviews_v1(group_id,created_at);
CREATE TABLE group_shared_review_approvals_v1 (
 review_id TEXT NOT NULL REFERENCES group_shared_reviews_v1(review_id),
 member_id TEXT NOT NULL,
 user_id INTEGER NOT NULL REFERENCES users(id),
 selection_revision INTEGER NOT NULL,
 approved_at REAL NOT NULL,
 PRIMARY KEY(review_id,member_id),
 UNIQUE(review_id,user_id)
);
