-- Explicit opt-in, bound to a verified operator-supplied backup and epoch.
CREATE TABLE cart_evidence_policy_v1 (
 id INTEGER PRIMARY KEY CHECK(id=1), backup_path TEXT NOT NULL, backup_sha256 TEXT NOT NULL,
 recovery_binding TEXT NOT NULL, activated_at REAL NOT NULL
);
CREATE TABLE cart_reconstruction_evidence_v1 (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT,
 user_id INTEGER NOT NULL REFERENCES users(id), operation_id TEXT NOT NULL,
 request_hash TEXT NOT NULL, payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
 created_at REAL NOT NULL, UNIQUE(user_id,operation_id)
);
CREATE TABLE cart_evidence_delivery_v1 (
 sequence INTEGER PRIMARY KEY REFERENCES cart_reconstruction_evidence_v1(sequence),
 state TEXT NOT NULL CHECK(state IN ('PENDING','CLAIMED','RETRY','DONE','DEAD')),
 worker TEXT, fence INTEGER NOT NULL DEFAULT 0, lease_until REAL,
 attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
 acknowledged_at REAL
);
