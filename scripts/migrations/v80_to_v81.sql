-- gaia-compat: backward
-- Migration v80 -> v81: each seal records the content of the migration it applied.
--
-- schema_version.checksum is the SHA-256 of the migration file a seal applied.
-- Two release lines that number different migrations the same way would
-- otherwise see each other's seal and skip their own file; with the checksum
-- the bootstrap refuses a build whose file under a sealed number differs or is
-- missing. Nullable: older builds keep writing, and only the migrations a run
-- applies get a checksum; seals made before it stay NULL, unverified.
ALTER TABLE schema_version ADD COLUMN checksum TEXT;
