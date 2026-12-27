-- Optional backup-bound capture for supported reviewed cart proposals.
CREATE TABLE proposal_reconstruction_policy_v1 (
 id INTEGER PRIMARY KEY CHECK(id=1), backup_path TEXT NOT NULL,
 backup_sha256 TEXT NOT NULL, recovery_binding TEXT NOT NULL
);
CREATE TABLE proposal_reconstruction_evidence_v1 (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
 proposal_hash TEXT NOT NULL, payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
 UNIQUE(user_id,proposal_hash)
);
