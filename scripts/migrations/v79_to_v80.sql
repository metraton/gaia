-- gaia-compat: backward
-- Migration v79 -> v80: a plan change remembers which failed gates the user signed over.
--
-- plan_changes.signed_failed_gates is written by `gaia plan change approve
-- --rewrites-failed-gate`, the signed form: the failed gates the change reached
-- when the user approved it. apply refuses a failed gate outside that list, so
-- a gate that fails between an unsigned approve and the apply still reaches the
-- user. Nullable and forward-only: a change approved before v80 records none.
--
-- Backward: older code reads plan_changes rows by column name and never touches
-- this one; it applies such a change without the check.

ALTER TABLE plan_changes ADD COLUMN signed_failed_gates TEXT;
