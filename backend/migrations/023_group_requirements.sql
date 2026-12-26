-- Participant-owned additional constraints. They never authorize a checkout.
CREATE TABLE collaborative_requirements_v1 (
 group_id TEXT NOT NULL,
 user_id INTEGER NOT NULL,
 requirement_id TEXT NOT NULL UNIQUE,
 revision INTEGER NOT NULL CHECK(revision >= 1),
 payload TEXT NOT NULL,
 PRIMARY KEY(group_id,user_id),
 FOREIGN KEY(group_id,user_id) REFERENCES collaborative_members_v1(group_id,user_id) ON DELETE CASCADE
);
