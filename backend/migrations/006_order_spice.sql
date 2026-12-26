CREATE TABLE IF NOT EXISTS cart_unverified_spice (
    user_id INTEGER PRIMARY KEY REFERENCES users(id)
);
