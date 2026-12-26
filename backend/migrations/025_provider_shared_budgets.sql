-- Optional durable provider-wide estimated token admission. Limits persist.
CREATE TABLE IF NOT EXISTS provider_shared_budgets_v1 (
 provider TEXT PRIMARY KEY CHECK(provider IN ('groq','openai')),
 token_limit INTEGER NOT NULL CHECK(token_limit BETWEEN 1 AND 1000000000),
 created REAL NOT NULL
);
