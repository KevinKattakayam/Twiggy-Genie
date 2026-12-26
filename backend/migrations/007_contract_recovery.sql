CREATE TABLE IF NOT EXISTS contract_attempts (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    proposal_hash TEXT NOT NULL,
    expires_at REAL NOT NULL,
    outcome TEXT CHECK(outcome IN ('APPLIED','REJECTED'))
);
