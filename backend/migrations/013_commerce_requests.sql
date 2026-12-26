CREATE TABLE IF NOT EXISTS commerce_requests (
    request_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    state TEXT NOT NULL,
    expires_at REAL NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'closed'))
);
CREATE INDEX IF NOT EXISTS commerce_requests_owner ON commerce_requests(user_id, status);
