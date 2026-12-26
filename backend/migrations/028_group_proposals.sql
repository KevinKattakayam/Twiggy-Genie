-- Reviewed group selections: no checkout or raw customer requirement payloads.
CREATE TABLE group_proposals_v1 (
 proposal_id TEXT PRIMARY KEY, group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 host_user_id INTEGER NOT NULL REFERENCES users(id), group_revision INTEGER NOT NULL,
 bindings TEXT NOT NULL, account_fingerprint TEXT NOT NULL, slots TEXT NOT NULL, assignment TEXT NOT NULL,
 request_hash TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('PREPARED','COMMITTED')),
 result_revision INTEGER, expires_at REAL NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX group_proposals_group_v1 ON group_proposals_v1(group_id,created_at);
CREATE TABLE group_proposal_approvals_v1 (
 proposal_id TEXT NOT NULL REFERENCES group_proposals_v1(proposal_id),
 user_id INTEGER NOT NULL REFERENCES users(id), selection_revision INTEGER NOT NULL,
 approved_at REAL NOT NULL, PRIMARY KEY(proposal_id,user_id)
);
