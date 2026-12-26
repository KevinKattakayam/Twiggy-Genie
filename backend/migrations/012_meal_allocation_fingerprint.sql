CREATE TABLE IF NOT EXISTS meal_allocation_fingerprints (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    state_hash TEXT NOT NULL
);
