-- gaia-compat: backward
-- Migration v76 -> v77: a declared command form binds the code it runs.
--
-- command_declarations.files: the JSON seals ({path, sha256} or {path, stat})
--   of the script the form runs and the local files it names, taken when the
--   form is declared. A read declaration frees the form only while the same
--   files seal the same way; a row without seals frees nothing.
--
-- Backward: older code never reads or writes the column.

ALTER TABLE command_declarations ADD COLUMN files TEXT;
