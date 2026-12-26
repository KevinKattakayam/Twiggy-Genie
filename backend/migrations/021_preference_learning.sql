CREATE TABLE IF NOT EXISTS preference_learning_v1 (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    enabled INTEGER NOT NULL CHECK (enabled IN (0,1)),
    since REAL NOT NULL,
    updated_at REAL NOT NULL
);
