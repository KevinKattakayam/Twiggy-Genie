CREATE TABLE group_restaurant_lifecycle_v1 (
    parent_order_id TEXT NOT NULL,
    restaurant_id TEXT NOT NULL,
    step_seconds INTEGER NOT NULL CHECK(step_seconds > 0),
    PRIMARY KEY(parent_order_id, restaurant_id),
    FOREIGN KEY(parent_order_id, restaurant_id)
        REFERENCES group_order_partitions_v1(parent_order_id, restaurant_id) ON DELETE CASCADE
);
