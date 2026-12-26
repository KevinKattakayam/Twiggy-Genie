CREATE TABLE IF NOT EXISTS cart_order_diet (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    request_diet TEXT NOT NULL CHECK(request_diet IN ('veg', 'jain', 'eggetarian'))
);
