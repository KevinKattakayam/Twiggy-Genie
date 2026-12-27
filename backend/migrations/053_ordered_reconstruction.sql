-- Opt-in ordering for eligible, already-reconstructable placement and group checkout evidence.
CREATE TABLE ordered_reconstruction_policy_v1 (
 id INTEGER PRIMARY KEY CHECK(id=1), backup_path TEXT NOT NULL,
 backup_sha256 TEXT NOT NULL, recovery_binding TEXT NOT NULL
);
CREATE TABLE ordered_reconstruction_journal_v1 (
 sequence INTEGER PRIMARY KEY, payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
 source_type TEXT NOT NULL, source_id TEXT NOT NULL,
 UNIQUE(source_type,source_id)
);
CREATE TABLE ordered_reconstruction_applied_v1 (
 sequence INTEGER PRIMARY KEY, payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL
);
