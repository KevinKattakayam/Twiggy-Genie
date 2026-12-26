-- Captured checkout reviews are non-authorizing historical evidence. Kept in a
-- separate table so existing operation receipt constraints remain unchanged.
CREATE TABLE group_checkout_review_receipts_v1 (
 receipt_id TEXT PRIMARY KEY,
 group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 event_type TEXT NOT NULL CHECK(event_type='CHECKOUT_PREPARED'),
 operation_ref TEXT NOT NULL,
 payload TEXT NOT NULL,
 payload_sha256 TEXT NOT NULL,
 created_at REAL NOT NULL,
 UNIQUE(group_id,event_type,operation_ref)
);
CREATE INDEX group_checkout_review_receipts_group_v1 ON group_checkout_review_receipts_v1(group_id,created_at);
CREATE TABLE group_checkout_review_receipt_members_v1 (
 receipt_id TEXT NOT NULL REFERENCES group_checkout_review_receipts_v1(receipt_id),
 user_id INTEGER NOT NULL REFERENCES users(id), member_id TEXT NOT NULL,
 PRIMARY KEY(receipt_id,member_id), UNIQUE(receipt_id,user_id)
);
