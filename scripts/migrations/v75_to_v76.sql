-- gaia-compat: backward
-- Migration v75 -> v76: a plan change can be withdrawn and can name gates.
--
-- plan_changes.withdrawn_at / withdrawn_reason: a withdrawn change keeps its
--   row and the status it was withdrawn from; a set withdrawn_at reads as
--   'withdrawn' and no longer blocks the plan's next request. Columns, not a
--   new status value: widening the status CHECK needs a table rebuild, which
--   is breaking and reaches existing rows.
-- plan_change_gates: the gates a proposal names for an affected task; apply
--   stales only those on that task.
--
-- Backward: older code never writes the new columns or table; it reads a
-- withdrawn change as still open and stales every gate of an affected task.

ALTER TABLE plan_changes ADD COLUMN withdrawn_at TEXT;
ALTER TABLE plan_changes ADD COLUMN withdrawn_reason TEXT;

CREATE TABLE IF NOT EXISTS plan_change_gates (
    change_id INTEGER NOT NULL,
    gate_id   INTEGER NOT NULL,
    PRIMARY KEY (change_id, gate_id),
    FOREIGN KEY (change_id) REFERENCES plan_changes(id) ON DELETE CASCADE,
    FOREIGN KEY (gate_id) REFERENCES task_gates(id) ON DELETE CASCADE
);
