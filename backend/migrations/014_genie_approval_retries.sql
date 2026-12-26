CREATE TABLE IF NOT EXISTS genie_approval_retries (
    session_hash TEXT PRIMARY KEY REFERENCES genie_recovery(session_hash) ON DELETE CASCADE,
    review_hash TEXT NOT NULL,
    stage TEXT NOT NULL CHECK(stage IN ('order','high_value'))
);
