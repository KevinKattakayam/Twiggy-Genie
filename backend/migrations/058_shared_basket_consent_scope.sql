CREATE TABLE group_shared_consent_scope_v1 (
    review_id TEXT NOT NULL REFERENCES group_shared_reviews_v1(review_id),
    member_id TEXT NOT NULL,
    shared_budget_paise INTEGER,
    allow_multiple_restaurants INTEGER NOT NULL CHECK(allow_multiple_restaurants IN (0,1)),
    PRIMARY KEY(review_id, member_id)
);
