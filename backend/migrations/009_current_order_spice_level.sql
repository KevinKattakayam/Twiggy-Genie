CREATE TABLE IF NOT EXISTS cart_spice_levels (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    min_spice_level INTEGER CHECK(min_spice_level IS NULL OR min_spice_level BETWEEN 1 AND 5),
    max_spice_level INTEGER CHECK(max_spice_level IS NULL OR max_spice_level BETWEEN 1 AND 5),
    CHECK(min_spice_level IS NOT NULL OR max_spice_level IS NOT NULL),
    CHECK(min_spice_level IS NULL OR max_spice_level IS NULL OR min_spice_level <= max_spice_level)
);
