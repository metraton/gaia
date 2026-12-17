-- gaia-compat: backward
-- Migration v80 -> v81: each seal records the content of the migration it applied.
--
-- schema_version.checksum is the SHA-256 of the migration file a seal applied.
-- Two release lines that number different migrations the same way would
-- otherwise see each other's seal and skip their own file; with the checksum
-- the bootstrap refuses a build whose file under a sealed number differs.
-- Nullable: older builds keep writing, and the build that applies v81 fills in
-- the seals made before it from the files it ships.
ALTER TABLE schema_version ADD COLUMN checksum TEXT;
