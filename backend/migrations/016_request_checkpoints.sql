CREATE TABLE IF NOT EXISTS request_checkpoints_v1 (
    request_id TEXT PRIMARY KEY REFERENCES commerce_requests(request_id) ON DELETE CASCADE,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    workflow_id TEXT,
    request_revision INTEGER NOT NULL CHECK(request_revision >= 1),
    checkpoint_revision INTEGER NOT NULL CHECK(checkpoint_revision >= 1),
    stage TEXT NOT NULL CHECK(stage IN ('READY','AWAITING_CLARIFICATION')),
    state_fingerprint TEXT NOT NULL,
    cart_version INTEGER NOT NULL,
    intent_revision INTEGER NOT NULL,
    catalog_generation TEXT NOT NULL,
    catalog_revision INTEGER NOT NULL,
    recovery_epoch INTEGER,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1 CHECK(schema_version = 1)
);
CREATE INDEX IF NOT EXISTS request_checkpoints_owner_v1 ON request_checkpoints_v1(owner_id,expires_at);
