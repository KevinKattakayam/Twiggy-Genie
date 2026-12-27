-- Optional backup-bound capture of committed combined group checkouts.
CREATE TABLE group_checkout_reconstruction_policy_v1 (
 id INTEGER PRIMARY KEY CHECK(id=1), backup_path TEXT NOT NULL,
 backup_sha256 TEXT NOT NULL, recovery_binding TEXT NOT NULL
);
CREATE TABLE group_checkout_reconstruction_evidence_v1 (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL,
 checkout_id TEXT NOT NULL, payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
 UNIQUE(group_id,checkout_id)
);
