CREATE TABLE IF NOT EXISTS twiggy_app_v1.catalog_provenance_v1 (
 singleton boolean PRIMARY KEY DEFAULT TRUE CHECK(singleton),
 generation text NOT NULL,
 revision bigint NOT NULL CHECK(revision > 0),
 source_sha256 text NOT NULL CHECK(source_sha256 ~ '^[0-9a-f]{64}$'),
 availability_policy text NOT NULL CHECK(availability_policy IN ('strict','listed'))
);
CREATE TABLE IF NOT EXISTS twiggy_app_v1.catalog_provenance_history_v1 (
 generation text NOT NULL,
 revision bigint NOT NULL CHECK(revision > 0),
 source text NOT NULL,
 source_sha256 text NOT NULL CHECK(source_sha256 ~ '^[0-9a-f]{64}$'),
 availability_policy text NOT NULL CHECK(availability_policy IN ('strict','listed')),
 PRIMARY KEY(generation,revision)
);
INSERT INTO twiggy_app_v1.schema_migrations(version) VALUES (7) ON CONFLICT DO NOTHING;
