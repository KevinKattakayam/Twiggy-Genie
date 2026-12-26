-- Opt-in export policy. Previously completed events are not retroactively covered.
CREATE TABLE order_evidence_policy_v1 (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), stream_id TEXT NOT NULL UNIQUE,
 directory TEXT NOT NULL, declared_domain TEXT NOT NULL, directory_device INTEGER NOT NULL,
 directory_inode INTEGER NOT NULL, recovery_binding TEXT NOT NULL, activated_at REAL NOT NULL,
 prior_completed INTEGER NOT NULL
);
CREATE TABLE order_evidence_export_acks_v1 (
 event_id TEXT PRIMARY KEY REFERENCES order_lifecycle_outbox_v1(event_id),
 stream_id TEXT NOT NULL, payload_sha256 TEXT NOT NULL, exported_at REAL NOT NULL
);
CREATE TRIGGER order_evidence_required_before_done_v1
BEFORE UPDATE OF state ON order_lifecycle_outbox_v1
WHEN NEW.state='DONE' AND OLD.state!='DONE'
 AND EXISTS (SELECT 1 FROM order_evidence_policy_v1)
 AND NOT EXISTS (SELECT 1 FROM order_evidence_export_acks_v1 a
   JOIN order_evidence_policy_v1 p ON a.stream_id=p.stream_id WHERE a.event_id=NEW.event_id)
BEGIN SELECT RAISE(ABORT,'Required evidence not exported'); END;
