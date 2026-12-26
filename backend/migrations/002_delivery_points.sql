CREATE TABLE IF NOT EXISTS delivery_points (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    latitude REAL NOT NULL CHECK(latitude BETWEEN -90 AND 90),
    longitude REAL NOT NULL CHECK(longitude BETWEEN -180 AND 180)
);
