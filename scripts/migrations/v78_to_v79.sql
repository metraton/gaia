-- gaia-compat: backward
-- Migration v78 -> v79: a decision names what concluded it.
--
-- memory.backing is written by `gaia memory add --backing` and shown by
-- `memory show`, `memory list --json` and `memory story`: the commit, artifact,
-- fact row or contract conclusion a decision rests on. Nullable and
-- forward-only: a row written before v79 has no recorded backing, so nothing
-- is backfilled.
--
-- Backward: older code selects memory columns by name and ignores this one.

ALTER TABLE memory ADD COLUMN backing TEXT;
