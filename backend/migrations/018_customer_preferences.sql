CREATE TABLE IF NOT EXISTS customer_preferences_v1 (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK(revision >= 1),
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    cuisines TEXT NOT NULL,
    preferred_spice INTEGER CHECK(preferred_spice BETWEEN 1 AND 5),
    preferred_budget_paise INTEGER CHECK(preferred_budget_paise BETWEEN 0 AND 1000000000),
    expires_at REAL,
    updated_at REAL NOT NULL
);
