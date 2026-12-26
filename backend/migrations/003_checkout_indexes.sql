CREATE INDEX IF NOT EXISTS recovery_by_user_and_expiry ON genie_recovery(user_id, expires_at);
CREATE INDEX IF NOT EXISTS orders_by_user_and_date ON orders(user_id, placed_at DESC);
CREATE INDEX IF NOT EXISTS tokens_by_user ON tokens(user_id);
