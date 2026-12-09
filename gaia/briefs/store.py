"""
gaia.briefs.store -- DB operations for briefs / plans / dependencies.

Connections come from gaia.store.writer._connect. Tables: `briefs`,
`acceptance_criteria`, `milestones`, `brief_dependencies`, `plans`, `tasks`,
plus `briefs_fts` (FTS5 mirror).

This module does NOT consult the ``agent_permissions`` DB table (which gates
*scanner-owned* tables like apps/projects and has no human-CLI escape hatch).
Brief content is user-driven (``gaia brief`` from the user's terminal) or
orchestrator-authored, so ``upsert_brief`` instead consults the env-var
dispatch-identity content guard (``_assert_dispatch_can_write_content`` in
``gaia.state.permissions``): a human/orchestrator-main-session call (no
``GAIA_DISPATCH_AGENT``) is always allowed, while a dispatched subagent that is
not an authorized author is blocked.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from gaia.briefs.serializer import (
    parse_brief_markdown,
    serialize_brief_to_markdown,
)
from gaia.store.writer import _connect, _ensure_workspace_row
from gaia.state.gate_validation import validate_gate


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_FTS_SAFE = re.compile(r"^[A-Za-z0-9_*\s\"]+$")


def _prepare_fts_query(query: str) -> str:
    """Return an FTS5-safe MATCH expression.

    FTS5 treats characters such as ``-``, ``:``, ``(``, ``)`` as operators
    or column qualifiers; an unquoted ``foo-bar`` raises ``no such column:
    bar``. To keep callers' lives easy we quote the entire query as a phrase
    when it contains anything other than alphanumerics, underscores, ``*``,
    spaces, and quotes.
    """
    q = (query or "").strip()
    if not q:
        return q
    if _FTS_SAFE.match(q):
        return q
    # Escape inner double quotes by doubling (FTS5 phrase-quoting rule)
    return '"' + q.replace('"', '""') + '"'


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_BRIEF_COLUMNS = (
    "status", "surface_type", "title", "objective", "context",
    "approach", "out_of_scope", "topic_key",
)


def _row_to_dict(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


# ---------------------------------------------------------------------------
# upsert_brief
# ---------------------------------------------------------------------------

def upsert_brief(
    workspace: str,
    name: str,
    fields: Mapping[str, Any],
    *,
    db_path: Path | None = None,
) -> dict:
    """Insert or update a brief row and its child rows (ACs, milestones, deps).

    Args:
        workspace: workspace identity (workspaces.name).
        name: bare brief name (no prefix).
        fields: dict matching the parse_brief_markdown shape; recognized keys:
            ``status``, ``surface_type``, ``topic_key``, ``title``,
            ``objective``, ``context``, ``approach``, ``out_of_scope``,
            ``acceptance_criteria``, ``milestones``, ``dependencies``, and
            ``project`` -- the project_identity a new brief is created for,
            written on insert only; an existing brief keeps its project.
        db_path: optional explicit DB path (tests).

    An AC/milestone `status` set via `gaia ac set-status` / `gaia milestone
    set-status` survives this call even though `fields["acceptance_criteria"]`
    / `fields["milestones"]` carry no `status` key (the markdown round-trip
    does not feed it back): each child row's prior status is matched by its
    natural identity (`ac_id` for ACs, `name` for milestones) and reapplied.
    Status is never read from `fields` -- `gaia ac/milestone set-status`
    remain the only way to change it.

    Returns:
        ``{"status": "applied", "brief_id": int, "acs": int, "milestones": int}``,
        plus ``stale_tasks`` when an AC description changed.

    Raises:
        ContentWriteForbidden: when GAIA_DISPATCH_AGENT names a dispatched agent
            that is not authorized to author brief content. A human CLI call or
            orchestrator main session (no dispatch identity) is always allowed.
    """
    from gaia.state.permissions import _assert_dispatch_can_write_content
    _assert_dispatch_can_write_content("briefs")

    changed_ac_ids: list[str] = []
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            _ensure_workspace_row(con, workspace)

            existing = con.execute(
                "SELECT id FROM briefs WHERE workspace = ? AND name = ?",
                (workspace, name),
            ).fetchone()

            now = _now_iso()
            data = {col: fields.get(col) for col in _BRIEF_COLUMNS}
            # Normalize status to a non-null default
            if not data.get("status"):
                data["status"] = "draft"

            if existing is None:
                con.execute(
                    """
                    INSERT INTO briefs (workspace, name, status, surface_type, title,
                                        objective, context, approach, out_of_scope,
                                        topic_key, project, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        workspace, name,
                        data["status"], data["surface_type"], data["title"],
                        data["objective"], data["context"], data["approach"],
                        data["out_of_scope"], data["topic_key"],
                        fields.get("project"), now, now,
                    ),
                )
                brief_id = con.execute(
                    "SELECT id FROM briefs WHERE workspace = ? AND name = ?",
                    (workspace, name),
                ).fetchone()["id"]
            else:
                brief_id = existing["id"]
                con.execute(
                    """
                    UPDATE briefs SET
                        status = ?, surface_type = ?, title = ?,
                        objective = ?, context = ?, approach = ?,
                        out_of_scope = ?, topic_key = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        data["status"], data["surface_type"], data["title"],
                        data["objective"], data["context"], data["approach"],
                        data["out_of_scope"], data["topic_key"], now, brief_id,
                    ),
                )

            # Replace ACs and milestones (full sync semantics). The full sync
            # DELETEs and re-INSERTs every child row, so a status set by
            # `gaia ac/milestone set-status` (not carried through the markdown
            # round-trip) would otherwise fall back to the schema DEFAULT
            # 'pending' on every edit. Snapshot the pre-DELETE status keyed by
            # the natural identity of each row (ac_id / name) and carry it
            # forward for any row that survives the sync; a row with no prior
            # match is genuinely new and starts 'pending' as the schema
            # intends, and a row dropped from `fields` is simply not
            # reinserted (removed, not resurrected).
            prior_acs = con.execute(
                "SELECT ac_id, status, description FROM acceptance_criteria "
                "WHERE brief_id = ?",
                (brief_id,),
            ).fetchall()
            existing_ac_status = {row["ac_id"]: row["status"] for row in prior_acs}
            existing_ac_description = {row["ac_id"]: row["description"] for row in prior_acs}
            con.execute("DELETE FROM acceptance_criteria WHERE brief_id = ?", (brief_id,))
            ac_count = 0
            for ac in fields.get("acceptance_criteria") or []:
                shape = ac.get("evidence_shape")
                if isinstance(shape, (dict, list)):
                    shape = json.dumps(shape, sort_keys=True)
                ac_id = ac.get("ac_id", "")
                if (
                    ac_id in existing_ac_description
                    and existing_ac_description[ac_id] != ac.get("description", "")
                ):
                    changed_ac_ids.append(ac_id)
                con.execute(
                    """
                    INSERT INTO acceptance_criteria
                        (brief_id, ac_id, description, evidence_type,
                         evidence_shape, artifact_path, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        brief_id,
                        ac_id,
                        ac.get("description", ""),
                        ac.get("evidence_type"),
                        shape,
                        ac.get("artifact_path"),
                        existing_ac_status.get(ac_id, "pending"),
                    ),
                )
                ac_count += 1

            existing_ms_status = {
                row["name"]: row["status"]
                for row in con.execute(
                    "SELECT name, status FROM milestones WHERE brief_id = ?",
                    (brief_id,),
                ).fetchall()
            }
            con.execute("DELETE FROM milestones WHERE brief_id = ?", (brief_id,))
            ms_count = 0
            for idx, m in enumerate(fields.get("milestones") or [], start=1):
                m_name = m.get("name", f"M{idx}")
                con.execute(
                    """
                    INSERT INTO milestones
                        (brief_id, order_num, name, description, status)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        brief_id, idx,
                        m_name,
                        m.get("description", ""),
                        existing_ms_status.get(m_name, "pending"),
                    ),
                )
                ms_count += 1

            # Dependencies: replace edges originating at this brief
            con.execute(
                "DELETE FROM brief_dependencies WHERE brief_id = ?",
                (brief_id,),
            )
            for dep_name in fields.get("dependencies") or []:
                target = con.execute(
                    "SELECT id FROM briefs WHERE workspace = ? AND name = ?",
                    (workspace, dep_name),
                ).fetchone()
                if target is None:
                    # Skip dangling deps (target not yet imported)
                    continue
                con.execute(
                    """
                    INSERT OR IGNORE INTO brief_dependencies (brief_id, depends_on_id)
                    VALUES (?, ?)
                    """,
                    (brief_id, target["id"]),
                )

            con.commit()
        except Exception:
            con.rollback()
            raise
    finally:
        con.close()

    result = {
        "status": "applied",
        "brief_id": brief_id,
        "acs": ac_count,
        "milestones": ms_count,
    }
    if changed_ac_ids:
        from gaia.store.writer import mark_criterion_verdicts_stale

        result["stale_tasks"] = mark_criterion_verdicts_stale(
            workspace, name, changed_ac_ids, db_path=db_path
        )
    return result


# ---------------------------------------------------------------------------
# list_briefs
# ---------------------------------------------------------------------------

def list_briefs(
    workspace: str,
    *,
    status: str | None = None,
    db_path: Path | None = None,
) -> list[dict]:
    """Return briefs for a workspace, optionally filtered by status."""
    con = _connect(db_path)
    try:
        if status is None:
            rows = con.execute(
                "SELECT id, name, status, surface_type, title, updated_at "
                "FROM briefs WHERE workspace = ? ORDER BY name",
                (workspace,),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT id, name, status, surface_type, title, updated_at "
                "FROM briefs WHERE workspace = ? AND status = ? ORDER BY name",
                (workspace, status),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


# ---------------------------------------------------------------------------
# get_brief
# ---------------------------------------------------------------------------

def get_brief_by_id(
    brief_id: int,
    *,
    db_path: Path | None = None,
) -> dict | None:
    """Return the full brief dict by numeric primary key, or None.

    Like :func:`get_brief` but resolves by ``id`` instead of
    ``(workspace, name)``. Used by ``gaia brief show <int>`` so users can
    look up a brief by its DB id without knowing which workspace it lives in.
    """
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT * FROM briefs WHERE id = ?",
            (brief_id,),
        ).fetchone()
        if row is None:
            return None

        brief: dict[str, Any] = dict(row)
        brief.pop("workspace", None)

        ac_rows = con.execute(
            "SELECT ac_id, description, evidence_type, evidence_shape, "
            "artifact_path, status "
            "FROM acceptance_criteria WHERE brief_id = ? ORDER BY id",
            (brief["id"],),
        ).fetchall()
        acs: list[dict] = []
        for ar in ac_rows:
            shape = ar["evidence_shape"]
            if shape:
                try:
                    shape = json.loads(shape)
                except Exception:
                    pass
            acs.append({
                "ac_id": ar["ac_id"],
                "description": ar["description"],
                "evidence_type": ar["evidence_type"],
                "evidence_shape": shape,
                "artifact_path": ar["artifact_path"],
                "status": ar["status"],
            })
        brief["acceptance_criteria"] = acs

        ms_rows = con.execute(
            "SELECT order_num, name, description, status FROM milestones "
            "WHERE brief_id = ? ORDER BY order_num",
            (brief["id"],),
        ).fetchall()
        brief["milestones"] = [
            {"order_num": m["order_num"], "name": m["name"],
             "description": m["description"], "status": m["status"]}
            for m in ms_rows
        ]

        dep_rows = con.execute(
            "SELECT b2.name FROM brief_dependencies bd "
            "JOIN briefs b2 ON b2.id = bd.depends_on_id "
            "WHERE bd.brief_id = ? ORDER BY b2.name",
            (brief["id"],),
        ).fetchall()
        brief["dependencies"] = [r["name"] for r in dep_rows]
        brief["decisions"] = _read_decisions(con, brief["id"])

        return brief
    finally:
        con.close()


def find_brief_workspaces(
    name: str,
    *,
    db_path: Path | None = None,
) -> list[str]:
    """Return all workspace names that contain a brief with the given slug.

    Used by ``gaia brief show`` to emit a helpful cross-workspace hint when
    a brief is not found in the resolved workspace.  Returns an empty list
    when no brief with that name exists anywhere.
    """
    con = _connect(db_path)
    try:
        rows = con.execute(
            "SELECT workspace FROM briefs WHERE name = ? ORDER BY workspace",
            (name,),
        ).fetchall()
        return [r["workspace"] for r in rows]
    finally:
        con.close()


class AmbiguousBriefName(LookupError):
    """A brief name missing from the resolved workspace is held by several."""

    def __init__(self, name: str, workspace: str, holders: list[str]):
        self.name = name
        self.workspace = workspace
        self.holders = holders
        named = ", ".join(repr(w) for w in holders)
        super().__init__(
            f"brief '{name}' is not in workspace '{workspace}' and exists in "
            f"several: {named} -- pass --workspace=<workspace> to choose one"
        )


def brief_home(
    workspace: str,
    name: str,
    *,
    db_path: Path | None = None,
) -> str:
    """Return the workspace that holds brief ``name`` as seen from ``workspace``.

    ``workspace`` itself when it holds the brief or when no workspace does (the
    caller then reports its own not-found or creates there); otherwise the one
    workspace that holds it. Raises :class:`AmbiguousBriefName` when several
    do, never picking one silently.
    """
    holders = find_brief_workspaces(name, db_path=db_path)
    if not holders or workspace in holders:
        return workspace
    if len(holders) == 1:
        return holders[0]
    raise AmbiguousBriefName(name, workspace, holders)


def get_brief(
    workspace: str,
    name: str,
    *,
    db_path: Path | None = None,
) -> dict | None:
    """Return the full brief dict (incl. ACs, milestones, deps) or None."""
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT * FROM briefs WHERE workspace = ? AND name = ?",
            (workspace, name),
        ).fetchone()
        if row is None:
            return None

        brief: dict[str, Any] = dict(row)
        brief.pop("workspace", None)

        ac_rows = con.execute(
            "SELECT ac_id, description, evidence_type, evidence_shape, "
            "artifact_path, status "
            "FROM acceptance_criteria WHERE brief_id = ? ORDER BY id",
            (brief["id"],),
        ).fetchall()
        acs: list[dict] = []
        for ar in ac_rows:
            shape = ar["evidence_shape"]
            if shape:
                try:
                    shape = json.loads(shape)
                except Exception:
                    pass
            acs.append({
                "ac_id": ar["ac_id"],
                "description": ar["description"],
                "evidence_type": ar["evidence_type"],
                "evidence_shape": shape,
                "artifact_path": ar["artifact_path"],
                "status": ar["status"],
            })
        brief["acceptance_criteria"] = acs

        ms_rows = con.execute(
            "SELECT order_num, name, description, status FROM milestones "
            "WHERE brief_id = ? ORDER BY order_num",
            (brief["id"],),
        ).fetchall()
        brief["milestones"] = [
            {"order_num": m["order_num"], "name": m["name"],
             "description": m["description"], "status": m["status"]}
            for m in ms_rows
        ]

        dep_rows = con.execute(
            "SELECT b2.name FROM brief_dependencies bd "
            "JOIN briefs b2 ON b2.id = bd.depends_on_id "
            "WHERE bd.brief_id = ? ORDER BY b2.name",
            (brief["id"],),
        ).fetchall()
        brief["dependencies"] = [r["name"] for r in dep_rows]
        brief["decisions"] = _read_decisions(con, brief["id"])

        return brief
    finally:
        con.close()


# ---------------------------------------------------------------------------
# close_brief
# ---------------------------------------------------------------------------

def close_brief(
    workspace: str,
    name: str,
    *,
    db_path: Path | None = None,
) -> bool:
    """Set the brief status to 'closed' and update updated_at.

    Raises StateTransitionForbidden for a dispatched agent that is not a curator.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("briefs")

    con = _connect(db_path)
    try:
        cur = con.execute(
            "UPDATE briefs SET status = 'closed', updated_at = ? "
            "WHERE workspace = ? AND name = ?",
            (_now_iso(), workspace, name),
        )
        con.commit()
        return cur.rowcount > 0
    finally:
        con.close()


def close_brief_verified(
    workspace: str,
    name: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Close a brief and its active plan, but only if verify passes for the closed state.

    Verify runs against the closed state first (``verify_brief(closing=True)``,
    which also reports the pending ACs that compute done); a refusal writes
    nothing. Only then are the plan closed, those ACs synced and the brief closed.
    Returns ``{"closed": bool, "synced": [ac_id], "inconsistencies": [...]}``.

    Raises StateTransitionForbidden for a dispatched agent that is not a curator,
    ValueError when the brief is missing or its plan cannot be closed (paused).
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    from gaia.store.writer import set_plan_status, set_ac_status

    _assert_dispatch_can_advance_state("briefs")

    verdict = verify_brief(workspace, name, closing=True, db_path=db_path)
    if not verdict["pass"]:
        return {"closed": False, "synced": [], "inconsistencies": verdict["inconsistencies"]}

    con = _connect(db_path)
    try:
        plan = con.execute(
            "SELECT p.status FROM plans p JOIN briefs b ON b.id = p.brief_id "
            "WHERE b.workspace = ? AND b.name = ?",
            (workspace, name),
        ).fetchone()
    finally:
        con.close()
    if plan is not None and plan["status"] == "active":
        set_plan_status(workspace, name, "closed", db_path=db_path)
    for ac_id in verdict["synced"]:
        set_ac_status(workspace, name, ac_id, "done", db_path=db_path)
    close_brief(workspace, name, db_path=db_path)
    return {"closed": True, "synced": verdict["synced"], "inconsistencies": []}


_RETIRABLE_STATUSES = ("draft", "open", "in-progress")


def _ac_computes_done(status: str, covering: list[dict], has_positive_evidence: bool) -> bool:
    """An AC is done when it is not descoped, live tasks cover it, all of them are done, and positive evidence exists."""
    return (
        status != "descoped"
        and bool(covering)
        and all(t["done"] for t in covering)
        and has_positive_evidence
    )


def _acs_done_after_skips(state: dict, newly_skipped: set[int]) -> set[str]:
    """The AC ids of ``state`` (derive_brief_state) that compute done once ``newly_skipped`` tasks are skipped."""
    live = [
        t for t in state["tasks"]
        if t["status"] != "skipped" and t["order_num"] not in newly_skipped
    ]
    return {
        ac["ac_id"] for ac in state["acceptance_criteria"]
        if _ac_computes_done(
            ac["status"],
            [t for t in live if ac["ac_id"] in t["covers"]],
            ac["has_positive_evidence"],
        )
    }


def retire_brief(
    workspace: str,
    name: str,
    reason: str,
    *,
    descope_open: bool = False,
    db_path: Path | None = None,
) -> dict:
    """Archive an overtaken brief and close its plan, ``reason`` recorded as a decision, not a handoff.

    With ``descope_open`` what would block the retirement is settled in the same
    transaction instead: a paused plan is resumed, every open task skipped and
    every open AC that does not compute done (once those skips are counted)
    descoped, each recorded as a decision carrying ``reason``.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("briefs")
    if descope_open:
        for table in ("plans", "tasks", "acceptance_criteria"):
            _assert_dispatch_can_advance_state(table)

    if not reason or not reason.strip():
        raise ValueError("a retirement needs a reason (--reason); it is recorded as a brief decision")
    reason = reason.strip()

    con = _connect(db_path)
    try:
        brief = con.execute(
            "SELECT id, status FROM briefs WHERE workspace = ? AND name = ?",
            (workspace, name),
        ).fetchone()
        if brief is None:
            raise ValueError(f"brief '{name}' not found in workspace '{workspace}'")
        old_status = brief["status"] or "draft"
        if old_status not in _RETIRABLE_STATUSES:
            hint = (
                f"use 'gaia brief set-status {name} archived'"
                if old_status == "closed" else "nothing to retire"
            )
            raise ValueError(
                f"brief '{name}' is '{old_status}'; only {list(_RETIRABLE_STATUSES)} "
                f"briefs are retired -- {hint}"
            )

        plan = con.execute(
            "SELECT id, status, pause_reason FROM plans WHERE brief_id = ?", (brief["id"],)
        ).fetchone()
        open_tasks = [] if plan is None else [
            (task["order_num"], task["status"]) for task in con.execute(
                "SELECT order_num, status FROM tasks WHERE plan_id = ? "
                "AND status NOT IN ('done', 'skipped') ORDER BY order_num",
                (plan["id"],),
            )
        ]
        paused_for = plan["pause_reason"] if plan is not None else None
        blockers = []
        if paused_for is not None and not descope_open:
            blockers.append(
                f"plan is paused ({paused_for}) -- 'gaia plan resume {name}' first"
            )
        if not descope_open:
            blockers += [
                f"task order_num={order} is '{status}' -- mark it done or skipped"
                for order, status in open_tasks
            ]
        computes_done = _acs_done_after_skips(
            derive_brief_state(workspace, name, db_path=db_path),
            {order for order, _ in open_tasks} if descope_open else set(),
        )
        synced, descoped = [], []
        for ac in con.execute(
            "SELECT ac_id, status FROM acceptance_criteria WHERE brief_id = ? "
            "AND status NOT IN ('done', 'descoped') ORDER BY id",
            (brief["id"],),
        ):
            if ac["status"] == "pending" and ac["ac_id"] in computes_done:
                synced.append(ac["ac_id"])
            elif descope_open:
                descoped.append((ac["ac_id"], ac["status"]))
            else:
                blockers.append(f"AC '{ac['ac_id']}' is '{ac['status']}' -- mark it done or descoped")
        result = {
            "retired": False,
            "blockers": blockers,
            "synced": [] if blockers else synced,
            "old_status": old_status,
            "plan_old_status": plan["status"] if plan is not None else None,
            "decision_id": None,
            "resumed_plan_pause": None,
            "skipped_tasks": [],
            "descoped_acs": [],
        }
        if blockers:
            return result

        now = _now_iso()
        if descope_open:
            if paused_for is not None:
                con.execute(
                    "UPDATE plans SET paused_at = NULL, pause_reason = NULL, updated_at = ? "
                    "WHERE id = ?",
                    (now, plan["id"]),
                )
            for order, _ in open_tasks:
                con.execute(
                    "UPDATE tasks SET status = 'skipped' WHERE plan_id = ? AND order_num = ?",
                    (plan["id"], order),
                )
            if open_tasks:
                con.execute(
                    "INSERT INTO brief_decisions (brief_id, decision) VALUES (?, ?)",
                    (brief["id"], "Tasks " + ", ".join(f"T{o}" for o, _ in open_tasks)
                     + f" pending -> skipped at retirement: {reason}"),
                )
            for ac_id, ac_status in descoped:
                con.execute(
                    "UPDATE acceptance_criteria SET status = 'descoped' "
                    "WHERE brief_id = ? AND ac_id = ?",
                    (brief["id"], ac_id),
                )
                con.execute(
                    "INSERT INTO brief_decisions (brief_id, decision) VALUES (?, ?)",
                    (brief["id"], f"{ac_id} {ac_status} -> descoped at retirement: {reason}"),
                )
            result.update(
                resumed_plan_pause=paused_for,
                skipped_tasks=[o for o, _ in open_tasks],
                descoped_acs=[a for a, _ in descoped],
            )

        for ac_id in synced:
            con.execute(
                "UPDATE acceptance_criteria SET status = 'done' WHERE brief_id = ? AND ac_id = ?",
                (brief["id"], ac_id),
            )

        cur = con.execute(
            "INSERT INTO brief_decisions (brief_id, decision) VALUES (?, ?)",
            (brief["id"], f"Retired without completion: {reason}"),
        )
        if plan is not None and plan["status"] != "closed":
            con.execute(
                "UPDATE plans SET status = 'closed', updated_at = ? WHERE id = ?",
                (now, plan["id"]),
            )
        con.execute(
            "UPDATE briefs SET status = 'archived', updated_at = ? WHERE id = ?",
            (now, brief["id"]),
        )
        con.commit()
        return {**result, "retired": True, "decision_id": cur.lastrowid}
    finally:
        con.close()


# Legal brief status transitions; the statuses are gaia.state.VALID_BRIEF_STATUSES.
_LEGAL_TRANSITIONS: dict[str, set[str]] = {
    # draft -> closed/archived: real-world shortcut for briefs implemented
    # directly without an explicit planning intermediate (i.e. the work
    # was small enough to skip open/in-progress).
    "draft": {"open", "closed", "archived"},
    "open": {"in-progress"},
    "in-progress": {"closed"},
    "closed": {"archived", "open"},  # archived (normal flow) or reopened
    "archived": set(),
}

# set_status_brief rejects any status outside this set; gaia.briefs re-exports it.
from gaia.state import VALID_BRIEF_STATUSES as VALID_STATUSES  # noqa: E402


def _project_identity(workspace: str, project: str, db_path: Path | None) -> str:
    """The project_identity of project ``project`` of ``workspace``, else ``project`` if it is one."""
    from gaia.store.writer import resolve_project_ref

    try:
        return resolve_project_ref(workspace, project, db_path=db_path)
    except ValueError:
        con = _connect(db_path)
        try:
            known = con.execute(
                "SELECT 1 FROM projects WHERE project_identity = ? LIMIT 1", (project,)
            ).fetchone()
        finally:
            con.close()
    if known is None:
        raise ValueError(
            f"project {project!r} is neither a project of workspace {workspace!r} "
            f"nor a known project identity"
        )
    return project


def set_brief_project(
    workspace: str,
    name: str,
    project: str | None,
    *,
    force: bool = False,
    dry_run: bool = False,
    db_path: Path | None = None,
) -> dict:
    """Tag brief ``name`` of ``workspace`` with ``project``.

    ``project`` is a project name of ``workspace`` or the project_identity of a
    project in any workspace, so a brief can be tagged before or after its
    project moves. A brief tagged with a project of its own workspace moves
    with it (``gaia project move``); ``project`` None clears the tag, making it
    a workspace-level brief again. Returns ``{"mode", "workspace", "brief",
    "project", "previous"}`` with ``project`` the resolved project_identity; a
    dry-run writes nothing.

    Raises:
        ContentWriteForbidden: the dispatched agent may not tag briefs.
        ValueError: the brief does not exist in ``workspace``, ``project``
            names no project, or the brief is tagged with another project and
            ``force`` is off.
    """
    from gaia.state.permissions import _assert_dispatch_can_tag_brief_project

    _assert_dispatch_can_tag_brief_project()
    identity = _project_identity(workspace, project, db_path) if project is not None else None
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT id, project FROM briefs WHERE workspace = ? AND name = ?",
            (workspace, name),
        ).fetchone()
        if row is None:
            raise ValueError(f"brief '{name}' not found in workspace '{workspace}'")
        if identity is not None and row["project"] not in (None, identity) and not force:
            raise ValueError(
                f"brief '{name}' already belongs to project {row['project']!r}; "
                f"pass --force to retag it"
            )
        if not dry_run and row["project"] != identity:
            con.execute(
                "UPDATE briefs SET project = ?, updated_at = ? WHERE id = ?",
                (identity, _now_iso(), row["id"]),
            )
            con.commit()
    finally:
        con.close()
    return {
        "mode": "dry-run" if dry_run else "applied",
        "workspace": workspace,
        "brief": name,
        "project": identity,
        "previous": row["project"],
    }


def set_status_brief(
    workspace: str,
    name: str,
    new_status: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Transition a brief's ``status`` after validating the move is legal.

    Returns ``{"old_status": str, "new_status": str, "name": str}`` on success.

    Raises:
        ValueError: when the brief does not exist, ``new_status`` is not in
            :data:`VALID_STATUSES`, or the transition from current to new is
            not in :data:`_LEGAL_TRANSITIONS`.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("briefs")

    if new_status not in VALID_STATUSES:
        raise ValueError(
            f"invalid status '{new_status}'; must be one of {list(VALID_STATUSES)}"
        )

    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT id, status FROM briefs WHERE workspace = ? AND name = ?",
            (workspace, name),
        ).fetchone()
        if row is None:
            raise ValueError(
                f"brief '{name}' not found in workspace '{workspace}'"
            )

        old_status = row["status"] or "draft"

        if old_status == new_status:
            # No-op; treat as legal idempotent transition.
            return {
                "name": name,
                "old_status": old_status,
                "new_status": new_status,
                "action": "noop",
            }

        allowed = _LEGAL_TRANSITIONS.get(old_status, set())
        if new_status not in allowed:
            retire = (
                f"; a brief whose work was overtaken is archived with "
                f"'gaia brief retire {name} --reason <why>'"
                if new_status == "archived" and old_status in _RETIRABLE_STATUSES else ""
            )
            raise ValueError(
                f"illegal transition '{old_status}' -> '{new_status}' for "
                f"brief '{name}'; allowed from '{old_status}': "
                f"{sorted(allowed) or '(none)'}{retire}"
            )

        con.execute(
            "UPDATE briefs SET status = ?, updated_at = ? WHERE id = ?",
            (new_status, _now_iso(), row["id"]),
        )
        con.commit()
        return {
            "name": name,
            "old_status": old_status,
            "new_status": new_status,
            "action": "updated",
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# delete_brief (used by tests and `gaia brief delete`)
# ---------------------------------------------------------------------------

def delete_brief(
    workspace: str,
    name: str,
    *,
    db_path: Path | None = None,
) -> bool:
    """Hard-delete a brief, clearing its blob-backed evidence first.

    ``evidence`` rows disappear via ``ON DELETE CASCADE`` the instant the
    ``briefs`` row is removed, but a CASCADE never reaches the filesystem --
    once a blob-backed row is gone, its ``artifact_path`` is gone with it and
    nothing can clean up the file it named. So every evidence row for this
    brief that carries an ``artifact_path`` is deleted explicitly through
    ``gaia.evidence.store.delete_evidence`` (which removes the FS blob before
    its row) BEFORE the brief row itself is deleted. Inline evidence (no
    ``artifact_path``) has no filesystem footprint and is left to the
    CASCADE.
    """
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT id FROM briefs WHERE workspace = ? AND name = ?",
            (workspace, name),
        ).fetchone()
        if row is None:
            return False
        brief_id = row["id"]
        blob_evidence_ids = [
            r["id"]
            for r in con.execute(
                "SELECT id FROM evidence WHERE brief_id = ? "
                "AND artifact_path IS NOT NULL",
                (brief_id,),
            ).fetchall()
        ]
    finally:
        con.close()

    if blob_evidence_ids:
        from gaia.evidence.store import delete_evidence
        for evidence_id in blob_evidence_ids:
            delete_evidence(evidence_id, db_path=db_path)

    con = _connect(db_path)
    try:
        cur = con.execute(
            "DELETE FROM briefs WHERE workspace = ? AND name = ?",
            (workspace, name),
        )
        con.commit()
        return cur.rowcount > 0
    finally:
        con.close()


# ---------------------------------------------------------------------------
# get_dependencies (recursive, depth-limited)
# ---------------------------------------------------------------------------

def get_dependencies(
    workspace: str,
    name: str,
    *,
    db_path: Path | None = None,
    max_depth: int = 32,
) -> list[dict]:
    """Return a list of {name, depth} representing the transitive closure
    of dependencies for the given brief.
    """
    con = _connect(db_path)
    try:
        root = con.execute(
            "SELECT id FROM briefs WHERE workspace = ? AND name = ?",
            (workspace, name),
        ).fetchone()
        if root is None:
            return []

        result: list[dict] = []
        seen: set[int] = set()
        frontier: list[tuple[int, int]] = [(root["id"], 0)]
        while frontier:
            current_id, depth = frontier.pop(0)
            if depth >= max_depth:
                continue
            rows = con.execute(
                "SELECT depends_on_id FROM brief_dependencies WHERE brief_id = ?",
                (current_id,),
            ).fetchall()
            for r in rows:
                dep_id = r["depends_on_id"]
                if dep_id in seen:
                    continue
                seen.add(dep_id)
                dep_row = con.execute(
                    "SELECT name FROM briefs WHERE id = ?",
                    (dep_id,),
                ).fetchone()
                if dep_row is None:
                    continue
                result.append({"name": dep_row["name"], "depth": depth + 1})
                frontier.append((dep_id, depth + 1))

        return result
    finally:
        con.close()


# ---------------------------------------------------------------------------
# search_briefs (FTS5)
# ---------------------------------------------------------------------------

def search_briefs(
    workspace: str,
    query: str,
    *,
    limit: int = 10,
    db_path: Path | None = None,
) -> list[dict]:
    """Run FTS5 MATCH against briefs_fts and join with the briefs table.

    Filters by ``workspace = workspace``; ranks by bm25.

    The query is quoted as a single FTS5 phrase iff it contains characters
    FTS5 treats as syntax (hyphen, colon, parens, etc). Multi-word queries
    are passed through unmodified to keep boolean syntax usable.
    """
    fts_query = _prepare_fts_query(query)
    con = _connect(db_path)
    try:
        rows = con.execute(
            """
            SELECT b.name, b.title, b.status,
                   snippet(briefs_fts, -1, '[', ']', '...', 16) AS snippet,
                   bm25(briefs_fts) AS rank
            FROM briefs_fts
            JOIN briefs b ON b.id = briefs_fts.rowid
            WHERE briefs_fts MATCH ?
              AND b.workspace = ?
            ORDER BY rank
            LIMIT ?
            """,
            (fts_query, workspace, limit),
        ).fetchall()
        return [
            {
                "name": r["name"],
                "title": r["title"],
                "status": r["status"],
                "snippet": r["snippet"],
                "rank": r["rank"],
            }
            for r in rows
        ]
    finally:
        con.close()


# Single-row AC mutation, bypassing the full sync of `upsert_brief`.
# acceptance_criteria is `curator_only=False` in DISPATCH_PERMISSIONS, so a
# dispatched subagent may mutate it.


def _resolve_brief_id_local(con, workspace: str, brief_name: str) -> int:
    row = con.execute(
        "SELECT id FROM briefs WHERE workspace = ? AND name = ?",
        (workspace, brief_name),
    ).fetchone()
    if row is None:
        raise ValueError(
            f"brief '{brief_name}' not found in workspace '{workspace}'"
        )
    return row["id"]


def add_ac(
    workspace: str,
    brief_name: str,
    ac_id: str,
    *,
    description: str | None = None,
    evidence_type: str | None = None,
    evidence_shape: Any = None,
    artifact_path: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Insert a new acceptance_criteria row.

    Raises ValueError on duplicate ac_id for the same brief or on missing brief.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("acceptance_criteria")

    if not ac_id or not ac_id.strip():
        raise ValueError("ac_id cannot be empty")

    shape = evidence_shape
    if isinstance(shape, (dict, list)):
        shape = json.dumps(shape, sort_keys=True)

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id_local(con, workspace, brief_name)
        existing = con.execute(
            "SELECT id FROM acceptance_criteria WHERE brief_id = ? AND ac_id = ?",
            (brief_id, ac_id),
        ).fetchone()
        if existing is not None:
            raise ValueError(
                f"AC '{ac_id}' already exists in brief '{brief_name}'"
            )

        con.execute(
            "INSERT INTO acceptance_criteria "
            "(brief_id, ac_id, description, evidence_type, evidence_shape, "
            " artifact_path) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (brief_id, ac_id, description or "", evidence_type, shape,
             artifact_path),
        )
        con.commit()
        return {
            "status": "applied",
            "action": "inserted",
            "brief_name": brief_name,
            "ac_id": ac_id,
        }
    finally:
        con.close()


def remove_ac(
    workspace: str,
    brief_name: str,
    ac_id: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Delete an acceptance_criteria row by (brief, ac_id).

    Raises ValueError if the brief or AC does not exist.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("acceptance_criteria")

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id_local(con, workspace, brief_name)
        cur = con.execute(
            "DELETE FROM acceptance_criteria WHERE brief_id = ? AND ac_id = ?",
            (brief_id, ac_id),
        )
        if cur.rowcount == 0:
            raise ValueError(
                f"AC '{ac_id}' not found in brief '{brief_name}'"
            )
        con.commit()
        return {
            "status": "applied",
            "action": "deleted",
            "brief_name": brief_name,
            "ac_id": ac_id,
        }
    finally:
        con.close()


def update_ac(
    workspace: str,
    brief_name: str,
    ac_id: str,
    *,
    description: str | None = None,
    evidence_type: str | None = None,
    evidence_shape: Any = None,
    artifact_path: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Update fields of an existing acceptance_criteria row.

    None fields are not modified. At least one non-None field must be passed.
    Raises ValueError if the AC or brief does not exist.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("acceptance_criteria")

    updates: dict[str, Any] = {}
    if description is not None:
        updates["description"] = description
    if evidence_type is not None:
        updates["evidence_type"] = evidence_type
    if evidence_shape is not None:
        shape = evidence_shape
        if isinstance(shape, (dict, list)):
            shape = json.dumps(shape, sort_keys=True)
        updates["evidence_shape"] = shape
    if artifact_path is not None:
        updates["artifact_path"] = artifact_path

    if not updates:
        raise ValueError("at least one field must be specified for update")

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id_local(con, workspace, brief_name)
        existing = con.execute(
            "SELECT id, description FROM acceptance_criteria "
            "WHERE brief_id = ? AND ac_id = ?",
            (brief_id, ac_id),
        ).fetchone()
        if existing is None:
            raise ValueError(
                f"AC '{ac_id}' not found in brief '{brief_name}'"
            )

        set_clauses = ", ".join(f"{k} = ?" for k in updates.keys())
        values = list(updates.values()) + [existing["id"]]
        con.execute(
            f"UPDATE acceptance_criteria SET {set_clauses} WHERE id = ?",
            values,
        )
        con.commit()
    finally:
        con.close()

    result = {
        "status": "applied",
        "action": "updated",
        "brief_name": brief_name,
        "ac_id": ac_id,
        "fields": list(updates.keys()),
    }
    if description is not None and description != existing["description"]:
        from gaia.store.writer import mark_criterion_verdicts_stale

        result["stale_tasks"] = mark_criterion_verdicts_stale(
            workspace, brief_name, [ac_id], db_path=db_path
        )
    return result


# Single-row milestone mutation. milestones is `curator_only=True` in
# DISPATCH_PERMISSIONS, so the guard rejects non-curator dispatches.


def add_milestone(
    workspace: str,
    brief_name: str,
    name: str,
    *,
    description: str | None = None,
    order_num: int | None = None,
    db_path: Path | None = None,
) -> dict:
    """Insert a new milestones row.

    If order_num is None, it auto-assigns to MAX(order_num)+1 for the brief.
    Raises ValueError on duplicate name within the brief or missing brief.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("milestones")

    if not name or not name.strip():
        raise ValueError("milestone name cannot be empty")

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id_local(con, workspace, brief_name)
        existing = con.execute(
            "SELECT id FROM milestones WHERE brief_id = ? AND name = ?",
            (brief_id, name),
        ).fetchone()
        if existing is not None:
            raise ValueError(
                f"milestone '{name}' already exists in brief '{brief_name}'"
            )

        if order_num is None:
            row = con.execute(
                "SELECT COALESCE(MAX(order_num), 0) AS max_o FROM milestones "
                "WHERE brief_id = ?",
                (brief_id,),
            ).fetchone()
            order_num = (row["max_o"] or 0) + 1

        con.execute(
            "INSERT INTO milestones (brief_id, order_num, name, description) "
            "VALUES (?, ?, ?, ?)",
            (brief_id, order_num, name, description or ""),
        )
        con.commit()
        return {
            "status": "applied",
            "action": "inserted",
            "brief_name": brief_name,
            "name": name,
            "order_num": order_num,
        }
    finally:
        con.close()


def remove_milestone(
    workspace: str,
    brief_name: str,
    name: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Delete a milestones row by (brief, name).

    Raises ValueError if the brief or milestone does not exist.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("milestones")

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id_local(con, workspace, brief_name)
        cur = con.execute(
            "DELETE FROM milestones WHERE brief_id = ? AND name = ?",
            (brief_id, name),
        )
        if cur.rowcount == 0:
            raise ValueError(
                f"milestone '{name}' not found in brief '{brief_name}'"
            )
        con.commit()
        return {
            "status": "applied",
            "action": "deleted",
            "brief_name": brief_name,
            "name": name,
        }
    finally:
        con.close()


def update_milestone(
    workspace: str,
    brief_name: str,
    name: str,
    *,
    new_name: str | None = None,
    description: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Update name or description of an existing milestone.

    None fields are not modified. Raises ValueError if the milestone or
    brief does not exist, or if no field is specified.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("milestones")

    updates: dict[str, Any] = {}
    if new_name is not None:
        if not new_name.strip():
            raise ValueError("new_name cannot be empty")
        updates["name"] = new_name
    if description is not None:
        updates["description"] = description

    if not updates:
        raise ValueError("at least one field must be specified for update")

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id_local(con, workspace, brief_name)
        existing = con.execute(
            "SELECT id FROM milestones WHERE brief_id = ? AND name = ?",
            (brief_id, name),
        ).fetchone()
        if existing is None:
            raise ValueError(
                f"milestone '{name}' not found in brief '{brief_name}'"
            )

        # If renaming, check for collision
        if "name" in updates and updates["name"] != name:
            collision = con.execute(
                "SELECT id FROM milestones WHERE brief_id = ? AND name = ?",
                (brief_id, updates["name"]),
            ).fetchone()
            if collision is not None:
                raise ValueError(
                    f"milestone '{updates['name']}' already exists in brief "
                    f"'{brief_name}'"
                )

        set_clauses = ", ".join(f"{k} = ?" for k in updates.keys())
        values = list(updates.values()) + [existing["id"]]
        con.execute(
            f"UPDATE milestones SET {set_clauses} WHERE id = ?",
            values,
        )
        con.commit()
        return {
            "status": "applied",
            "action": "updated",
            "brief_name": brief_name,
            "name": name,
            "fields": list(updates.keys()),
        }
    finally:
        con.close()



def _read_decisions(con: sqlite3.Connection, brief_id: int) -> dict[str, list[dict]]:
    """Split a brief's decisions into current and superseded, oldest first."""
    rows = [
        dict(r) for r in con.execute(
            "SELECT id, decision, rationale, supersedes_id, created_at "
            "FROM brief_decisions WHERE brief_id = ? ORDER BY id",
            (brief_id,),
        )
    ]
    superseded_by = {r["supersedes_id"]: r["id"] for r in rows if r["supersedes_id"]}
    current, superseded = [], []
    for row in rows:
        if row["id"] in superseded_by:
            superseded.append({**row, "superseded_by": superseded_by[row["id"]]})
        else:
            current.append(row)
    return {"current": current, "superseded": superseded}


def add_decision(
    workspace: str,
    brief_name: str,
    decision: str,
    *,
    rationale: str | None = None,
    supersedes: int | None = None,
    db_path: Path | None = None,
) -> dict:
    """Record a decision on the brief, optionally replacing an earlier one.

    ``supersedes`` must name a current decision of the same brief: a decision
    is replaced at most once, so the current set never holds two answers to
    the same question. Decisions are brief content, authored under the same
    permission as the brief itself. Returns the new row.
    """
    from gaia.state.permissions import _assert_dispatch_can_write_content
    _assert_dispatch_can_write_content("briefs")

    if not decision or not decision.strip():
        raise ValueError("decision text cannot be empty")
    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id_local(con, workspace, brief_name)
        if supersedes is not None:
            target = con.execute(
                "SELECT d.id, (SELECT id FROM brief_decisions r WHERE r.supersedes_id = d.id) "
                "AS replaced_by FROM brief_decisions d WHERE d.id = ? AND d.brief_id = ?",
                (supersedes, brief_id),
            ).fetchone()
            if target is None:
                raise ValueError(
                    f"decision id={supersedes} not found in brief '{brief_name}'"
                )
            if target["replaced_by"] is not None:
                raise ValueError(
                    f"decision id={supersedes} was already superseded by "
                    f"id={target['replaced_by']}; supersede that one instead"
                )
        cur = con.execute(
            "INSERT INTO brief_decisions (brief_id, decision, rationale, supersedes_id) "
            "VALUES (?, ?, ?, ?)",
            (brief_id, decision, rationale, supersedes),
        )
        con.commit()
        return dict(con.execute(
            "SELECT id, decision, rationale, supersedes_id, created_at "
            "FROM brief_decisions WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone())
    finally:
        con.close()


def derive_brief_state(
    workspace: str,
    name: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Derive the computed states of a brief's tasks and ACs, and its readiness.

    Nothing here is stored; every value follows from the rows:

    * task ``done``: closed (``tasks.status = 'done'``) AND either every gate
      passes with none stale, or the closure carries a current override.
    * task ``blocked``: open and waiting on a task that is neither done nor
      skipped (a skipped task was deliberately set aside and does not hold
      others back).
    * AC ``done``: not descoped, covered by at least one task that is not
      skipped, every such task done, and at least one positive evidence row. A
      skipped task gives up its coverage, so it neither satisfies nor holds back
      an AC.
    * ``ready_to_close``: every AC done or descoped (a brief with no AC is not).
    """
    from gaia.state.task_closure import derive_gate_verdict

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id_local(con, workspace, name)
        plan = con.execute(
            "SELECT id FROM plans WHERE brief_id = ?", (brief_id,)
        ).fetchone()
        task_rows = [] if plan is None else [
            dict(r) for r in con.execute(
                "SELECT id, order_num, status, close_override_event_id "
                "FROM tasks WHERE plan_id = ? ORDER BY order_num",
                (plan["id"],),
            )
        ]
        by_id = {t["id"]: t for t in task_rows}
        for task in task_rows:
            gates = [
                dict(g) for g in con.execute(
                    "SELECT id, status, stale_at, stale_reason FROM task_gates "
                    "WHERE task_id = ? ORDER BY id",
                    (task["id"],),
                )
            ]
            task["stale_gate_ids"] = [g["id"] for g in gates if g["stale_at"]]
            task["done"] = task["status"] == "done" and (
                derive_gate_verdict(gates).approving
                or task["close_override_event_id"] is not None
            )
            task["covers"] = [
                r["ac_id"] for r in con.execute(
                    "SELECT ac_id FROM task_acceptance_criteria WHERE task_id = ? "
                    "ORDER BY ac_id",
                    (task["id"],),
                )
            ]
            task["depends_on_ids"] = [
                r["depends_on_task_id"] for r in con.execute(
                    "SELECT depends_on_task_id FROM task_dependencies WHERE task_id = ?",
                    (task["id"],),
                )
            ]
        for task in task_rows:
            waiting = [
                by_id[d]["order_num"] for d in task["depends_on_ids"]
                if not by_id[d]["done"] and by_id[d]["status"] != "skipped"
            ]
            task["blocked_by"] = sorted(waiting)
            task["blocked"] = (
                bool(waiting) and not task["done"] and task["status"] != "skipped"
            )

        positive = {
            r["ac_id"] for r in con.execute(
                "SELECT DISTINCT ac_id FROM evidence "
                "WHERE brief_id = ? AND polarity = 'positive'",
                (brief_id,),
            )
        }
        acs = []
        for ac in con.execute(
            "SELECT ac_id, status FROM acceptance_criteria WHERE brief_id = ? ORDER BY id",
            (brief_id,),
        ):
            linked = [t for t in task_rows if ac["ac_id"] in t["covers"]]
            covering = [t for t in linked if t["status"] != "skipped"]
            acs.append({
                "ac_id": ac["ac_id"],
                "status": ac["status"],
                "done": _ac_computes_done(ac["status"], covering, ac["ac_id"] in positive),
                "covered_by": [t["order_num"] for t in covering],
                "skipped_cover": [t["order_num"] for t in linked if t["status"] == "skipped"],
                "has_positive_evidence": ac["ac_id"] in positive,
            })
    finally:
        con.close()

    return {
        "brief_name": name,
        "tasks": [
            {
                "order_num": t["order_num"],
                "status": t["status"],
                "done": t["done"],
                "blocked": t["blocked"],
                "blocked_by": t["blocked_by"],
                "covers": t["covers"],
                "stale_gate_ids": t["stale_gate_ids"],
            }
            for t in task_rows
        ],
        "acceptance_criteria": acs,
        "ready_to_close": bool(acs) and all(
            a["done"] or a["status"] == "descoped" for a in acs
        ),
    }


# The literal brief-spec tells authors to write and the planner stops on;
# changing its spelling here breaks that handshake unless both skills follow.
_CLARIFICATION_MARK = "FALTA ACLARAR:"


def verify_brief(
    workspace: str,
    name: str,
    *,
    closing: bool = False,
    db_path: Path | None = None,
) -> dict:
    """Run invariant checks on a brief and return a structured diagnosis.

    With ``closing`` the checks run against the state a close would leave (the
    brief closed, an active plan closed) and the transaction is rolled back, so
    nothing is written.

    Returns dict with keys:
      * brief_name (str)
      * inconsistencies (list[dict]): each dict has {kind, detail}
      * pass (bool): True if inconsistencies is empty
      * synced (list[str]): ac_ids a closing run would mark done (else empty)
    """
    con = _connect(db_path)
    try:
        brief_row = con.execute(
            "SELECT id, name, status FROM briefs WHERE workspace = ? AND name = ?",
            (workspace, name),
        ).fetchone()
        if brief_row is None:
            raise ValueError(
                f"brief '{name}' not found in workspace '{workspace}'"
            )
        brief_id = brief_row["id"]
        brief_status = brief_row["status"]

        inconsistencies: list[dict] = []

        synced: list[str] = []
        if closing:
            brief_status = "closed"
            synced = [
                ac["ac_id"]
                for ac in derive_brief_state(workspace, name, db_path=db_path)[
                    "acceptance_criteria"
                ]
                if ac["done"] and ac["status"] == "pending"
            ]
            for ac_id in synced:
                con.execute(
                    "UPDATE acceptance_criteria SET status = 'done' "
                    "WHERE brief_id = ? AND ac_id = ?",
                    (brief_id, ac_id),
                )
            con.execute("UPDATE briefs SET status = 'closed' WHERE id = ?", (brief_id,))
            con.execute(
                "UPDATE plans SET status = 'closed' WHERE brief_id = ? AND status = 'active'",
                (brief_id,),
            )
            for task in con.execute(
                "SELECT t.order_num, t.status FROM tasks t JOIN plans p ON p.id = t.plan_id "
                "WHERE p.brief_id = ? AND p.status = 'closed' "
                "AND t.status NOT IN ('done', 'skipped') ORDER BY t.order_num",
                (brief_id,),
            ):
                inconsistencies.append({
                    "kind": "closing_with_open_task",
                    "detail": (
                        f"task order_num={task['order_num']} is "
                        f"'{task['status']}' -- the plan cannot close with it open"
                    ),
                })

        # An AC is terminal when satisfied ('done') or deliberately dropped
        # ('descoped'); 'pending' and 'blocked' are still live.
        _AC_TERMINAL_STATUSES = ("done", "descoped")

        # Invariant 1: plans with zero tasks
        plan_row = con.execute(
            "SELECT id FROM plans WHERE brief_id = ?", (brief_id,)
        ).fetchone()
        plan_id = plan_row["id"] if plan_row else None

        if plan_id is not None:
            task_count = con.execute(
                "SELECT COUNT(*) AS c FROM tasks WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()["c"]
            if task_count == 0:
                inconsistencies.append({
                    "kind": "empty_plan",
                    "detail": f"plan for brief '{name}' has zero tasks",
                })

        # Invariant 2: tasks goal references an ac_id that does not exist on
        # the brief. Heuristic: scan task.goal for tokens like 'AC-<n>' and
        # confirm each one exists in acceptance_criteria(brief_id, ac_id).
        if plan_id is not None:
            ac_rows = con.execute(
                "SELECT ac_id FROM acceptance_criteria WHERE brief_id = ?",
                (brief_id,),
            ).fetchall()
            known_acs = {r["ac_id"] for r in ac_rows}

            ac_pattern = re.compile(r"\bAC-\d+\b")
            task_rows = con.execute(
                "SELECT order_num, goal FROM tasks WHERE plan_id = ?",
                (plan_id,),
            ).fetchall()
            for trow in task_rows:
                goal = trow["goal"] or ""
                for token in ac_pattern.findall(goal):
                    if token not in known_acs:
                        inconsistencies.append({
                            "kind": "orphan_task_ac_ref",
                            "detail": (
                                f"task order_num={trow['order_num']} references "
                                f"unknown AC '{token}'"
                            ),
                        })

        # Invariant 3: a done AC that promised evidence needs an artifact_path
        # or at least one evidence row; inline evidence has no artifact_path.
        bad_acs = con.execute(
            "SELECT ac.ac_id, ac.evidence_type, ac.artifact_path "
            "FROM acceptance_criteria ac "
            "WHERE ac.brief_id = ? AND ac.status = 'done' "
            "AND ac.evidence_type IS NOT NULL "
            "AND (ac.artifact_path IS NULL OR ac.artifact_path = '') "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM evidence e "
            "  WHERE e.brief_id = ac.brief_id AND e.ac_id = ac.ac_id"
            ")",
            (brief_id,),
        ).fetchall()
        for ac_row in bad_acs:
            inconsistencies.append({
                "kind": "done_ac_without_artifact",
                "detail": (
                    f"AC '{ac_row['ac_id']}' is status=done with "
                    f"evidence_type={ac_row['evidence_type']!r} but no "
                    "canonical evidence row or artifact_path"
                ),
            })

        # Invariant 4: plan is 'active' but all tasks are 'done' -> should be closed
        if plan_id is not None:
            plan_status = con.execute(
                "SELECT status FROM plans WHERE id = ?", (plan_id,)
            ).fetchone()["status"]
            if plan_status == "active":
                task_status_counts = con.execute(
                    "SELECT status, COUNT(*) AS c FROM tasks WHERE plan_id = ? "
                    "GROUP BY status",
                    (plan_id,),
                ).fetchall()
                statuses = {r["status"]: r["c"] for r in task_status_counts}
                total = sum(statuses.values())
                done_count = statuses.get("done", 0)
                if total > 0 and done_count == total:
                    inconsistencies.append({
                        "kind": "active_plan_all_tasks_done",
                        "detail": (
                            f"plan for brief '{name}' is 'active' but all "
                            f"{total} tasks are 'done' -- consider closing"
                        ),
                    })

        # Invariant 5: if a plan is closed, at least one agent_contract_handoffs
        # row with agent_state='COMPLETE' must exist for this brief.
        # Exempt for an archived brief: retire_brief closes its plan with a decision.
        if plan_id is not None and brief_status != "archived":
            plan_status_row = con.execute(
                "SELECT status FROM plans WHERE id = ?", (plan_id,)
            ).fetchone()
            if plan_status_row and plan_status_row["status"] == "closed":
                # Handoffs are bound to the brief through the plan's tasks, and a
                # verifier row through its producer: brief_id itself stays NULL
                # on CLI-finalized rows.
                complete_count = con.execute(
                    "SELECT COUNT(*) AS c FROM agent_contract_handoffs h "
                    "WHERE h.agent_state = 'COMPLETE' AND ("
                    " h.brief_id = :brief OR h.plan_id = :plan"
                    " OR h.plan_task_id IN (SELECT id FROM tasks WHERE plan_id = :plan)"
                    " OR h.parent_handoff_id IN (SELECT id FROM agent_contract_handoffs"
                    "  WHERE plan_id = :plan OR plan_task_id IN"
                    "  (SELECT id FROM tasks WHERE plan_id = :plan)))",
                    {"brief": brief_id, "plan": plan_id},
                ).fetchone()["c"]
                if complete_count == 0:
                    inconsistencies.append({
                        "kind": "closed_plan_without_completion_handoff",
                        "detail": (
                            f"plan for brief '{name}' is 'closed' but no "
                            f"agent_contract_handoffs row with agent_state='COMPLETE' "
                            f"exists for this brief"
                        ),
                    })

        # Invariant 6: if the most recent agent_contract_handoffs row for this
        # brief has agent_state != 'COMPLETE', the agent session ended without
        # completing. Surface as a stalled_handoff inconsistency.
        latest_handoff = con.execute(
            "SELECT id, agent_id, agent_state, created_at "
            "FROM agent_contract_handoffs "
            "WHERE brief_id = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (brief_id,),
        ).fetchone()
        if latest_handoff is not None and latest_handoff["agent_state"] != "COMPLETE":
            inconsistencies.append({
                "kind": "stalled_handoff",
                "detail": (
                    f"most recent handoff (agent_id='{latest_handoff['agent_id']}', "
                    f"created_at='{latest_handoff['created_at']}') has "
                    f"agent_state='{latest_handoff['agent_state']}' (not COMPLETE)"
                ),
            })

        # Invariant 7: a closed brief with an AC that is neither done nor
        # descoped. Makes `pass` False, so close_brief_verified refuses it.
        if brief_status == "closed":
            nonterminal_acs = con.execute(
                "SELECT ac_id, status FROM acceptance_criteria "
                "WHERE brief_id = ? "
                "AND status NOT IN ({}) "
                "ORDER BY ac_id".format(
                    ", ".join("?" for _ in _AC_TERMINAL_STATUSES)
                ),
                (brief_id, *_AC_TERMINAL_STATUSES),
            ).fetchall()
            for ac_row in nonterminal_acs:
                inconsistencies.append({
                    "kind": "closed_brief_nonterminal_ac",
                    "detail": (
                        f"brief '{name}' is 'closed' but AC '{ac_row['ac_id']}' "
                        f"is status='{ac_row['status']}' (not terminal; terminal "
                        f"set is {{done, descoped}}) -- the owning agent "
                        f"settles it: done on positive evidence, or descoped"
                    ),
                })

        # Invariant 8: a closed brief whose plan is not closed. Reported, not
        # repaired: outside the closing simulation nothing here changes a status.
        if brief_status == "closed" and plan_id is not None:
            plan_state = con.execute(
                "SELECT status FROM plans WHERE id = ?", (plan_id,)
            ).fetchone()
            if plan_state is not None and plan_state["status"] != "closed":
                inconsistencies.append({
                    "kind": "closed_brief_open_plan",
                    "detail": (
                        f"brief '{name}' is 'closed' but its plan is "
                        f"status='{plan_state['status']}' (not 'closed') -- "
                        f"close the plan or reopen the brief (no automatic "
                        f"cascade is performed)"
                    ),
                })

        # Invariant 9: gate well-formedness. A task with no task_gates row yields
        # task_missing_gate; a gate that validate_gate (gaia.state.gate_validation)
        # rejects yields task_malformed_gate carrying the validator errors.
        if plan_id is not None:
            gate_task_rows = con.execute(
                "SELECT id, order_num FROM tasks WHERE plan_id = ?",
                (plan_id,),
            ).fetchall()
            for trow in gate_task_rows:
                gate_rows = con.execute(
                    "SELECT verification_type, evidence_type, evidence_shape, "
                    "artifact_path, status FROM task_gates WHERE task_id = ?",
                    (trow["id"],),
                ).fetchall()
                if not gate_rows:
                    inconsistencies.append({
                        "kind": "task_missing_gate",
                        "detail": (
                            f"task order_num={trow['order_num']} has no "
                            f"task_gates row (every task must carry >=1 gate)"
                        ),
                    })
                    continue
                for grow in gate_rows:
                    gate = {
                        "verification_type": grow["verification_type"],
                        "evidence_type": grow["evidence_type"],
                        "evidence_shape": grow["evidence_shape"],
                        "artifact_path": grow["artifact_path"],
                        "status": grow["status"],
                    }
                    result = validate_gate(gate)
                    if result.ok is False:
                        inconsistencies.append({
                            "kind": "task_malformed_gate",
                            "detail": (
                                f"task order_num={trow['order_num']} has a "
                                f"malformed gate "
                                f"(verification_type={grow['verification_type']!r}): "
                                f"{'; '.join(result.errors)}"
                            ),
                        })

        # Invariant 10: coverage from the structured task->AC links. Once
        # a plan has tasks, every live AC needs at least one covering task, and
        # a link must name an AC the brief still has (AC rows are rewritten by
        # brief edits, so a link can outlive its AC).
        if plan_id is not None and task_count > 0:
            links = con.execute(
                "SELECT t.order_num, c.ac_id FROM task_acceptance_criteria c "
                "JOIN tasks t ON t.id = c.task_id WHERE t.plan_id = ? "
                "ORDER BY t.order_num, c.ac_id",
                (plan_id,),
            ).fetchall()
            covered = {r["ac_id"] for r in links}
            for ac_row in con.execute(
                "SELECT ac_id FROM acceptance_criteria "
                "WHERE brief_id = ? AND status != 'descoped' ORDER BY id",
                (brief_id,),
            ):
                if ac_row["ac_id"] not in covered:
                    inconsistencies.append({
                        "kind": "uncovered_ac",
                        "detail": (
                            f"AC '{ac_row['ac_id']}' is covered by no task -- "
                            f"the planner links a covering task"
                        ),
                    })
            for link in links:
                if link["ac_id"] not in known_acs:
                    inconsistencies.append({
                        "kind": "orphan_task_ac_ref",
                        "detail": (
                            f"task order_num={link['order_num']} covers unknown "
                            f"AC '{link['ac_id']}'"
                        ),
                    })

        # Invariant 11: a gate verdict recorded before its gate, task goal or
        # covered AC changed. The verdict is kept but proves nothing
        # until the gate is verified again.
        if plan_id is not None:
            for stale in con.execute(
                "SELECT g.id, g.status, g.stale_reason, t.order_num "
                "FROM task_gates g JOIN tasks t ON t.id = g.task_id "
                "WHERE t.plan_id = ? AND g.stale_at IS NOT NULL "
                "ORDER BY t.order_num, g.id",
                (plan_id,),
            ):
                inconsistencies.append({
                    "kind": "stale_gate_verdict",
                    "detail": (
                        f"gate id={stale['id']} on task order_num="
                        f"{stale['order_num']} keeps a stale '{stale['status']}' "
                        f"verdict ({stale['stale_reason']}); it must be verified again"
                    ),
                })

        # Invariant 12: an open question the brief author left for the user.
        # The planner refuses to plan past it, so it holds until the answer
        # replaces the literal mark.
        fields = con.execute(
            "SELECT objective, context, approach, out_of_scope FROM briefs "
            "WHERE id = ?",
            (brief_id,),
        ).fetchone()
        marked = [key for key in fields.keys()
                  if _CLARIFICATION_MARK in (fields[key] or "")]
        marked += [row["ac_id"] for row in con.execute(
            "SELECT ac_id, description FROM acceptance_criteria "
            "WHERE brief_id = ? ORDER BY id",
            (brief_id,),
        ) if _CLARIFICATION_MARK in (row["description"] or "")]
        for where in marked:
            inconsistencies.append({
                "kind": "unresolved_clarification",
                "detail": (
                    f"{where} still carries '{_CLARIFICATION_MARK}' -- the "
                    f"user's answer must replace it before planning past it"
                ),
            })

        # Invariant 13: done is computed (derive_brief_state), so a stored AC
        # status saying otherwise is stale. Descoped is a decision, not a
        # computation, and never contradicts.
        for ac in derive_brief_state(workspace, name, db_path=db_path)[
            "acceptance_criteria"
        ]:
            stored_done = ac["status"] == "done"
            if (ac["status"] == "descoped" or stored_done == ac["done"]
                    or ac["ac_id"] in synced):
                continue
            inconsistencies.append({
                "kind": "ac_status_contradicts_computed",
                "detail": (
                    f"AC '{ac['ac_id']}' is stored as '{ac['status']}' but "
                    f"computes as {'done' if ac['done'] else 'not done'} -- "
                    f"done follows from its covering tasks being done and "
                    f"positive evidence, not from the stored status"
                ),
            })

        return {
            "brief_name": name,
            "inconsistencies": inconsistencies,
            "pass": len(inconsistencies) == 0,
            "synced": synced,
        }
    finally:
        con.close()
