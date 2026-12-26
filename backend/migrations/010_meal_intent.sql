CREATE TABLE IF NOT EXISTS meal_intents (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    revision INTEGER NOT NULL DEFAULT 0 CHECK(revision >= 0),
    state TEXT NOT NULL
);
