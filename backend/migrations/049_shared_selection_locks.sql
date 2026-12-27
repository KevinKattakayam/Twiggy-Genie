-- Participant-owned locks bind one shared selection and its exact cost share.
CREATE TABLE group_shared_selection_locks_v1 (
 group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 selection_id TEXT NOT NULL, member_id TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES users(id),
 dish_id TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 20),
 weight INTEGER NOT NULL CHECK(weight BETWEEN 1 AND 10000), cost_paise INTEGER NOT NULL CHECK(cost_paise>=0),
 created_at REAL NOT NULL, PRIMARY KEY(group_id,selection_id,member_id)
);
CREATE INDEX group_shared_locks_member_v1 ON group_shared_selection_locks_v1(group_id,member_id);
