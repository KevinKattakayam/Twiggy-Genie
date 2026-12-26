-- Separate collaborative state: never authorizes checkout or exposes invitation secrets.
CREATE TABLE collaborative_groups_v1 (
 group_id TEXT PRIMARY KEY, host_user_id INTEGER NOT NULL REFERENCES users(id),
 revision INTEGER NOT NULL CHECK(revision>=1), shared_budget_paise INTEGER CHECK(shared_budget_paise IS NULL OR shared_budget_paise BETWEEN 0 AND 1000000000),
 state TEXT NOT NULL CHECK(state IN ('ACTIVE','CLOSED')), created_at REAL NOT NULL
);
CREATE TABLE collaborative_members_v1 (
 group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id), user_id INTEGER NOT NULL REFERENCES users(id),
 member_id TEXT NOT NULL UNIQUE, role TEXT NOT NULL CHECK(role IN ('HOST','PARTICIPANT')),
 selection_revision INTEGER NOT NULL CHECK(selection_revision>=0), budget_paise INTEGER CHECK(budget_paise IS NULL OR budget_paise BETWEEN 0 AND 1000000000),
 PRIMARY KEY(group_id,user_id)
);
CREATE TABLE collaborative_invites_v1 (
 invite_id TEXT PRIMARY KEY, group_id TEXT NOT NULL REFERENCES collaborative_groups_v1(group_id),
 token_hash TEXT NOT NULL UNIQUE, expires_at REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0,1)),
 used_by INTEGER REFERENCES users(id), created_at REAL NOT NULL
);
CREATE TABLE collaborative_selections_v1 (
 group_id TEXT NOT NULL, user_id INTEGER NOT NULL, dish_id TEXT NOT NULL,
 quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 20), locked INTEGER NOT NULL CHECK(locked IN (0,1)),
 PRIMARY KEY(group_id,user_id,dish_id),
 FOREIGN KEY(group_id,user_id) REFERENCES collaborative_members_v1(group_id,user_id) ON DELETE CASCADE
);
CREATE INDEX collaborative_invites_group_v1 ON collaborative_invites_v1(group_id);
