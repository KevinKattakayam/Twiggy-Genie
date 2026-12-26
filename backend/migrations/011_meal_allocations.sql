CREATE TABLE IF NOT EXISTS meal_allocations (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    intent_revision INTEGER NOT NULL,
    cart_version INTEGER NOT NULL,
    assignment TEXT NOT NULL
);
