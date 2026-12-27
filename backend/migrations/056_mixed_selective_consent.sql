CREATE TABLE group_mixed_consent_scope_v1 (
    review_id TEXT NOT NULL REFERENCES group_mixed_reviews_v1(review_id),
    member_id TEXT NOT NULL,
    scope TEXT NOT NULL CHECK(scope IN ('EQUIVALENT','DECLINED')),
    PRIMARY KEY(review_id,member_id)
);
CREATE TABLE group_mixed_carried_approvals_v1 (
    review_id TEXT NOT NULL REFERENCES group_mixed_reviews_v1(review_id),
    member_id TEXT NOT NULL,
    source_review_id TEXT NOT NULL REFERENCES group_mixed_reviews_v1(review_id),
    source_payload_sha256 TEXT NOT NULL,
    source_approved_at REAL NOT NULL,
    carried_at REAL NOT NULL,
    PRIMARY KEY(review_id,member_id)
);
