CREATE TABLE IF NOT EXISTS cart_item_limits (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    per_item_budget_paise INTEGER CHECK(per_item_budget_paise IS NULL OR per_item_budget_paise BETWEEN 0 AND 1000000000)
);
