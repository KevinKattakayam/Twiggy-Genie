-- An owner-scoped tombstone prevents an operation proven absent from being
-- dispatched after reconciliation. Never delete while its authority is live.
CREATE TABLE IF NOT EXISTS twiggy_app_v1.cart_operation_fences_v1 (
 user_id bigint NOT NULL REFERENCES twiggy_app_v1.users(id),
 operation_id text NOT NULL, recovery_epoch bigint NOT NULL CHECK(recovery_epoch>0),
 PRIMARY KEY(user_id,operation_id)
);
INSERT INTO twiggy_app_v1.schema_migrations(version) VALUES (5) ON CONFLICT DO NOTHING;
