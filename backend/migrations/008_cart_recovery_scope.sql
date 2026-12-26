CREATE TABLE IF NOT EXISTS cart_recovery_scope (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    database_id TEXT NOT NULL
);
