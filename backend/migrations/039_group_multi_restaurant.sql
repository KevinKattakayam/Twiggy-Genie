-- Explicit host-selected simulator policy. Absence retains the original mode.
CREATE TABLE group_restaurant_policy_v1 (
 group_id TEXT PRIMARY KEY REFERENCES collaborative_groups_v1(group_id),
 allow_multiple INTEGER NOT NULL CHECK(allow_multiple IN (0,1))
);
-- Locally atomic child records; no external merchant transactions are implied.
CREATE TABLE group_order_partitions_v1 (
 parent_order_id TEXT NOT NULL REFERENCES orders(id),
 restaurant_id TEXT NOT NULL, child_order_id TEXT NOT NULL UNIQUE,
 subtotal_paise INTEGER NOT NULL CHECK(subtotal_paise>=0), snapshot TEXT NOT NULL,
 PRIMARY KEY(parent_order_id,restaurant_id)
);
