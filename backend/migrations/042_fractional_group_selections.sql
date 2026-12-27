-- Customer-reviewed fractional selection. This does not authorize checkout.
CREATE TABLE group_fractional_selections_v1 (
 selection_id TEXT PRIMARY KEY,
 group_id TEXT NOT NULL UNIQUE REFERENCES collaborative_groups_v1(group_id),
 review_id TEXT NOT NULL UNIQUE REFERENCES group_shared_reviews_v1(review_id),
 group_revision INTEGER NOT NULL,
 quote_json TEXT NOT NULL,
 created_at REAL NOT NULL
);
