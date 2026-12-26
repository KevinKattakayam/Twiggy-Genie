-- PostgreSQL application vertical slice. The schema deliberately contains only
-- domains supported by the configured application capability gate.
CREATE SCHEMA IF NOT EXISTS twiggy_app_v1;
CREATE TABLE IF NOT EXISTS twiggy_app_v1.schema_migrations(version integer PRIMARY KEY);
CREATE TABLE IF NOT EXISTS twiggy_app_v1.recovery(singleton boolean PRIMARY KEY DEFAULT TRUE CHECK(singleton), epoch bigint NOT NULL CHECK(epoch>0), state text NOT NULL CHECK(state IN ('READY','BLOCKED')));
CREATE TABLE IF NOT EXISTS twiggy_app_v1.users(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,diet text NOT NULL,allergens jsonb NOT NULL,city text NOT NULL,budget integer NOT NULL CHECK(budget>=0),address text NOT NULL DEFAULT '',latitude double precision,longitude double precision);
CREATE TABLE IF NOT EXISTS twiggy_app_v1.accounts(user_id bigint PRIMARY KEY REFERENCES twiggy_app_v1.users(id),username text NOT NULL UNIQUE,password_hash text NOT NULL);
CREATE TABLE IF NOT EXISTS twiggy_app_v1.tokens(token_hash text PRIMARY KEY,user_id bigint NOT NULL REFERENCES twiggy_app_v1.users(id),expires_at double precision, revoked boolean NOT NULL DEFAULT false);
CREATE TABLE IF NOT EXISTS twiggy_app_v1.catalog(singleton boolean PRIMARY KEY DEFAULT TRUE CHECK(singleton),generation text NOT NULL,revision bigint NOT NULL CHECK(revision>0),source text NOT NULL,restaurants jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS twiggy_app_v1.carts(user_id bigint PRIMARY KEY REFERENCES twiggy_app_v1.users(id),version bigint NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS twiggy_app_v1.cart_items(user_id bigint NOT NULL REFERENCES twiggy_app_v1.users(id),dish_id text NOT NULL,quantity integer NOT NULL CHECK(quantity BETWEEN 1 AND 20),PRIMARY KEY(user_id,dish_id));
CREATE TABLE IF NOT EXISTS twiggy_app_v1.cart_operations(user_id bigint NOT NULL REFERENCES twiggy_app_v1.users(id),operation_id text NOT NULL,request_hash text NOT NULL,recovery_epoch bigint NOT NULL,catalog_generation text NOT NULL,catalog_revision bigint NOT NULL,result_version bigint NOT NULL,result jsonb NOT NULL,PRIMARY KEY(user_id,operation_id));
INSERT INTO twiggy_app_v1.schema_migrations(version) VALUES (1) ON CONFLICT DO NOTHING;
