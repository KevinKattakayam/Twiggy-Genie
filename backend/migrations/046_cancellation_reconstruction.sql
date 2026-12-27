-- Optional, backup-bound capture for identified simulated cancellations.
CREATE TABLE cancel_reconstruction_policy_v1 (
 id INTEGER PRIMARY KEY CHECK(id=1), backup_path TEXT NOT NULL,
 backup_sha256 TEXT NOT NULL, recovery_binding TEXT NOT NULL
);
CREATE TABLE cancel_reconstruction_evidence_v1 (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
 operation_id TEXT NOT NULL, payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
 UNIQUE(user_id,operation_id)
);
