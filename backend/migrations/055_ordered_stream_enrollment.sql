-- Existing ordered policies retain their original selected streams. Additional
-- streams are enrolled explicitly when a new ordered policy is created.
CREATE TABLE ordered_reconstruction_streams_v1 (
 source_type TEXT PRIMARY KEY
);
INSERT INTO ordered_reconstruction_streams_v1(source_type)
 SELECT 'placement' WHERE EXISTS (SELECT 1 FROM ordered_reconstruction_policy_v1 WHERE id=1);
INSERT INTO ordered_reconstruction_streams_v1(source_type)
 SELECT 'group_checkout' WHERE EXISTS (SELECT 1 FROM ordered_reconstruction_policy_v1 WHERE id=1);
