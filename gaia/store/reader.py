"""
gaia.store.reader -- analytical / read-only cross-surface queries.

This module is the read-side complement to ``gaia.store.writer``. It exists
so that callers (notably ``gaia query``) can ask analytical questions across
multiple substrate tables without each CLI growing its own ad-hoc SQL.

Design:
  * Pure read-only -- no INSERT/UPDATE/DELETE here.
  * Cross-surface -- queries can mix curated ``memory`` rows, ``episodes``,
    and the append-only ``harness_events`` mirror in a single result set.
  * Filter-driven -- callers pass a ``filters`` dict; the function builds
    one SELECT per surface, UNIONs the results in Python (each surface has
    a different schema), and returns a list of normalized dicts that all
    share the same shape.

The unified output row shape is:

    {
        "surface":   "memory" | "episodes" | "harness_events",
        "timestamp": ISO8601 string (best-effort -- updated_at / ts / ...),
        "type":      surface-specific string (memory.type, episodes.type,
                     harness_events.type),
        "agent":     agent name when known, else None,
        "summary":   short human-readable line for table display,
        "raw":       the original row as a plain dict (kept for JSON output),
    }
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from gaia.store.workspace_retire import workspace_scope


# ---------------------------------------------------------------------------
# Connection helper -- reuse writer's _connect to inherit schema bootstrap
# ---------------------------------------------------------------------------

def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    from gaia.store.writer import _connect as _writer_connect
    return _writer_connect(db_path)


# ---------------------------------------------------------------------------
# task_notifications reads (reports, reminders, routines)
# ---------------------------------------------------------------------------
#
# Used by the `gaia notifications list|show` CLI and by the hooks (SessionStart
# line + per-prompt counter). "Unread" here means open AND due now: due-ness is
# evaluated against the clock on every read and nothing is written. A scoped
# read includes the global (NULL-workspace) rows; ``workspace=None`` means all.

_OPEN = (
    "((kind = 'report' AND unread = 1) OR (kind <> 'report' AND closed_at IS NULL))"
)


def notification_scope(con: sqlite3.Connection, workspace: str | None) -> tuple[str, list]:
    """SQL ``AND`` clause and params limiting to ``workspace``, its aliases and global rows."""
    if workspace is None:
        return "", []
    scope = workspace_scope(con, workspace)
    marks = ",".join("?" * len(scope))
    return f" AND (workspace IN ({marks}) OR workspace IS NULL)", scope


def _due_rows(con: sqlite3.Connection, select: str, workspace: str | None,
              tail: str = "", tail_params: tuple = ()) -> list:
    from gaia import notifications_time as clock

    scope_sql, scope_params = notification_scope(con, workspace)
    return con.execute(
        f"{select} FROM task_notifications WHERE {_OPEN} "
        f"AND (due_at IS NULL OR due_at <= ?){scope_sql}{tail}",
        (clock.to_iso(clock.now_utc()), *scope_params, *tail_params),
    ).fetchall()


def list_unread_notifications(
    workspace: str | None = None,
    limit: int = 50,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Return notifications open and due now, newest first, as plain dicts.

    Each dict carries every task_notifications column. Fail-soft: returns []
    on any error.
    """
    try:
        con = _connect(db_path)
    except Exception:
        return []
    try:
        rows = _due_rows(
            con, "SELECT *", workspace,
            " ORDER BY COALESCE(due_at, created_at) DESC, id DESC LIMIT ?", (limit,),
        )
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        con.close()


def due_now(workspace: str | None = None) -> list[dict[str, Any]]:
    """The one rule ``## Due`` and the prompt line share: open notifications due now in ``workspace`` and global, reports excluded."""
    return [row for row in list_unread_notifications(workspace=workspace, limit=-1) if row["kind"] != "report"]


def latest_signal_id(db_path: Path | None = None) -> int:
    """Return the id of the newest signal, 0 when there is none or the table cannot be read."""
    try:
        con = _connect(db_path)
    except Exception:
        return 0
    try:
        return int(con.execute("SELECT COALESCE(MAX(id), 0) FROM signals").fetchone()[0])
    except Exception:
        return 0
    finally:
        con.close()


# An OpenCode child writes under its own session id, kept as harness_agent_id on
# the row its parent dispatched; a Claude Code subagent writes under the parent's.
_NOT_FROM_SESSION = (
    "(session_id IS NULL OR session_id NOT IN ("
    "SELECT ? UNION SELECT harness_agent_id FROM agent_contract_handoffs"
    " WHERE session_id = ? AND harness_agent_id IS NOT NULL))"
)


def signals_from_others(
    session_id: str,
    after_id: int = 0,
    upto_id: int | None = None,
    limit: int | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Return signals in ``(after_id, upto_id]`` not written by ``session_id`` or its children, newest first, with the memory row's current kind and placement; [] on error."""
    where = ["s.id > ?"]
    params: list[Any] = [after_id]
    if upto_id is not None:
        where.append("s.id <= ?")
        params.append(upto_id)
    if session_id:
        where.append(_NOT_FROM_SESSION)
        params += [session_id, session_id]
    sql = (
        "SELECT s.*, m.kind, m.description, m.initiative, m.project_ref, m.owner_level "
        "FROM signals s LEFT JOIN memory m "
        "ON s.source = 'memory' AND m.workspace = s.workspace AND m.name = s.ref "
        f"WHERE {' AND '.join(where)} ORDER BY s.id DESC"
    )
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    try:
        con = _connect(db_path)
    except Exception:
        return []
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    except Exception:
        return []
    finally:
        con.close()


def active_projects(db_path: Path | None = None) -> list[dict[str, Any]]:
    """Return every active project's workspace, name, path, group_name and project_identity; [] on error."""
    try:
        con = _connect(db_path)
    except Exception:
        return []
    try:
        return [dict(r) for r in con.execute(
            "SELECT workspace, name, path, group_name, project_identity FROM projects "
            "WHERE status = 'active' ORDER BY workspace, name"
        ).fetchall()]
    except Exception:
        return []
    finally:
        con.close()


def _read_only_rows(sql: str, params: tuple, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Rows of one SELECT run on a query_only connection, as dicts; [] on any error."""
    try:
        con = _ro_connect(db_path)
    except Exception:
        return []
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    except Exception:
        return []
    finally:
        con.close()


def pending_proposal_refs(db_path: Path | None = None) -> list[dict[str, Any]]:
    """Pending proposals oldest first, as id, kind and proposing contract only -- never the payload."""
    return _read_only_rows(
        "SELECT p.id, p.kind, h.contract_id FROM proposals p "
        "JOIN agent_contract_handoffs h ON h.id = p.handoff_id "
        "WHERE p.status = 'pending' ORDER BY p.id",
        (), db_path,
    )


def dispatched_handoffs(session_id: str, db_path: Path | None = None) -> list[dict[str, Any]]:
    """The session's turns still in the DISPATCHED row state, newest first; [] without a session."""
    if not session_id:
        return []
    return _read_only_rows(
        "SELECT contract_id, agent_id FROM agent_contract_handoffs "
        "WHERE session_id = ? AND agent_state = 'DISPATCHED' ORDER BY id DESC",
        (session_id,), db_path,
    )


def dispatch_counts_by_project(days: int, db_path: Path | None = None) -> dict[str, int]:
    """Turns dispatched in the last ``days`` days, counted per ``dispatch_project`` display ("name (/abs/path)").

    One grouped read; turns that named no project are left out. ``{}`` on any DB error.
    """
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = _read_only_rows(
        "SELECT dispatch_project, COUNT(*) AS turns FROM agent_contract_handoffs "
        "WHERE created_at >= ? AND dispatch_project IS NOT NULL GROUP BY dispatch_project",
        (since,), db_path,
    )
    return {row["dispatch_project"]: row["turns"] for row in rows}


def active_plan_heads(workspace: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Each active, unpaused plan with its brief and lowest-ordered pending task, limited to ``workspace`` and its aliases."""
    try:
        con = _ro_connect(db_path)
    except Exception:
        return []
    try:
        scope_sql, params = "", []
        if workspace is not None:
            scope = workspace_scope(con, workspace)
            scope_sql, params = f" AND b.workspace IN ({','.join('?' * len(scope))})", scope
        rows = con.execute(
            "SELECT p.id AS plan_id, b.name AS brief, t.id AS task_id, t.order_num AS task_order "
            "FROM plans p JOIN briefs b ON b.id = p.brief_id "
            "LEFT JOIN tasks t ON t.id = (SELECT id FROM tasks WHERE plan_id = p.id "
            "AND status = 'pending' ORDER BY order_num LIMIT 1) "
            f"WHERE p.status = 'active' AND p.paused_at IS NULL{scope_sql} ORDER BY p.id",
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        con.close()


def list_upcoming_notifications(
    workspace: str | None = None,
    limit: int = 50,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Return open reminders and routines, soonest due first, whether due yet or not."""
    try:
        con = _connect(db_path)
    except Exception:
        return []
    try:
        scope_sql, scope_params = notification_scope(con, workspace)
        rows = con.execute(
            f"SELECT * FROM task_notifications WHERE kind <> 'report' AND closed_at IS NULL"
            f"{scope_sql} ORDER BY due_at IS NOT NULL, due_at, id LIMIT ?",
            (*scope_params, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        con.close()


def get_notification(
    notification_id: int,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    """Return one task-notification by id as a plain dict, or None.

    Read-only; does NOT change the unread flag (that is `ack`'s job).
    """
    try:
        con = _connect(db_path)
    except Exception:
        return None
    try:
        row = con.execute(
            "SELECT * FROM task_notifications WHERE id = ?",
            (notification_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        con.close()


# ---------------------------------------------------------------------------
# memory reads -- a project's live-pending threads and standing anchors
# ---------------------------------------------------------------------------

def not_superseded(row: str = "memory") -> str:
    """SQL condition true while the ``memory`` row ``row`` is not the old end of a supersedes link.

    ``row`` is the table name or alias of that row in the enclosing query. The
    old end is matched by workspace and name, since a link across owners keeps
    it in ``dst_workspace`` rather than the link's own workspace.
    """
    return f"NOT EXISTS (SELECT 1 {_supersedes_links_to(row)})"


def superseded_by(row: str = "memory") -> str:
    """SQL expression naming, comma-joined, the rows that supersede ``row``; NULL while it stands."""
    return f"(SELECT group_concat(sl.src_name, ',') {_supersedes_links_to(row)})"


def _supersedes_links_to(row: str) -> str:
    return (
        "FROM memory_links sl "
        f"WHERE sl.kind = 'supersedes' AND sl.dst_name = {row}.name "
        f"AND COALESCE(sl.dst_workspace, sl.workspace) = {row}.workspace"
    )


_PENDING_THREADS_WITH_A_PROJECT = (
    "SELECT m.workspace, m.name, m.type, m.description, m.body, m.updated_at, "
    "       m.initiative, m.project_ref, m.class, m.status, "
    "       m.measured_at, m.method "
    "FROM memory m "
    "WHERE m.deleted_at IS NULL "
    "  AND m.class = 'thread' "
    "  AND m.status IN ('carry_forward', 'open') "
    "  AND (COALESCE(m.initiative, '') != '' OR COALESCE(m.project_ref, '') != '') "
    f"  AND {not_superseded('m')} "
    "ORDER BY COALESCE(m.updated_at, '') DESC"
)


def pending_threads_by_project(
    keys: list[str],
    db_path: Path | None = None,
) -> list[dict]:
    """Live-pending thread rows of the projects in ``keys``, freshest first.

    A project's pending work is one corpus whichever workspace wrote it, so
    no workspace filters the rows: a row belongs to a project when
    ``gaia.store.writer.canonical_project_key`` of its ``initiative`` and
    ``project_ref`` is in ``keys``. The thread predicate is
    ``bin/cli/memory.py::_PENDING_VIVO_SELECT``'s, both excluding superseded
    rows through :func:`not_superseded`; keep the two aligned, since this set is
    what ``gaia memory get-relevant --initiative`` returns and every
    "N more live-pending" count must equal it.

    Returns ``[]`` for empty ``keys`` and on any DB error -- never raises,
    since callers render it as an optional annotation or a best-effort read.
    """
    return _rows_of_projects(_PENDING_THREADS_WITH_A_PROJECT, keys, db_path)


_LIVE_ANCHORS_OF_A_PROJECT_WHERE = (
    "FROM memory m "
    "WHERE m.deleted_at IS NULL "
    "  AND m.class = 'anchor' "
    "  AND (COALESCE(m.initiative, '') != '' OR COALESCE(m.project_ref, '') != '') "
    f"  AND {not_superseded('m')} "
    "ORDER BY COALESCE(m.updated_at, '') DESC"
)

_LIVE_ANCHORS_WITH_A_PROJECT = (
    "SELECT m.workspace, m.name, m.type, m.description, m.body, m.updated_at, "
    "       m.initiative, m.project_ref, m.class, m.status, "
    "       m.measured_at, m.method "
    + _LIVE_ANCHORS_OF_A_PROJECT_WHERE
)

_LIVE_ANCHOR_INDEX_WITH_A_PROJECT = (
    "SELECT m.workspace, m.name, m.description, m.initiative, m.project_ref "
    + _LIVE_ANCHORS_OF_A_PROJECT_WHERE
)


def anchors_by_project(
    keys: list[str],
    db_path: Path | None = None,
) -> list[dict]:
    """Live anchor rows of the projects in ``keys``, freshest first, bodies included.

    The project's standing notes, from every workspace and matched by
    ``canonical_project_key`` exactly as :func:`pending_threads_by_project`
    matches its threads; a row another row supersedes is excluded. Returns
    ``[]`` for empty ``keys`` and on any DB error.
    """
    return _rows_of_projects(_LIVE_ANCHORS_WITH_A_PROJECT, keys, db_path)


def anchor_index_by_project(
    keys: list[str],
    db_path: Path | None = None,
) -> list[dict]:
    """:func:`anchors_by_project` without bodies: the same rows, freshest first, name and description only.

    For readers that announce the notes instead of carrying them, so a project
    with long standing notes costs a dispatch no body read.
    """
    return _rows_of_projects(_LIVE_ANCHOR_INDEX_WITH_A_PROJECT, keys, db_path)


def _rows_of_projects(select: str, keys: list[str], db_path: Path | None) -> list[dict]:
    """Rows of ``select`` whose canonical project key is in ``keys``; ``[]`` on any error."""
    if not keys:
        return []
    try:
        from gaia.store.writer import canonical_project_key
        con = _connect(db_path)
    except Exception:
        return []
    try:
        wanted = set(keys)
        return [
            dict(r) for r in con.execute(select)
            if canonical_project_key(r["project_ref"], r["initiative"]) in wanted
        ]
    except Exception:
        return []
    finally:
        con.close()


def memory_row_workspaces(
    name: str,
    *,
    include_deleted: bool = False,
    db_path: Path | None = None,
) -> list[str]:
    """Sorted workspaces holding a row ``name``, whatever its owner; tombstones only with ``include_deleted``, ``[]`` on any DB error."""
    try:
        con = _connect(db_path)
    except Exception:
        return []
    live = "" if include_deleted else " AND deleted_at IS NULL"
    try:
        rows = con.execute(
            f"SELECT DISTINCT workspace FROM memory WHERE name = ?{live} ORDER BY workspace",
            (name,),
        ).fetchall()
        return [r["workspace"] for r in rows]
    except Exception:
        return []
    finally:
        con.close()


def count_pending_by_initiative(
    initiatives: list[str],
    db_path: Path | None = None,
) -> dict[str, int]:
    """Live-pending thread count per project key, from every workspace.

    Counts :func:`pending_threads_by_project`, so a project's on-screen count
    and the corpus ``gaia memory get-relevant --initiative <key>`` returns
    agree by construction. Keys with no pending rows are absent.
    """
    from gaia.store.writer import canonical_project_key

    counts: dict[str, int] = {}
    for row in pending_threads_by_project(initiatives, db_path):
        key = canonical_project_key(row["project_ref"], row["initiative"])
        counts[key] = counts.get(key, 0) + 1
    return counts


# ---------------------------------------------------------------------------
# memory reads -- who the user is
# ---------------------------------------------------------------------------

# Every workspace, not the caller's: user memory belongs to no workspace,
# and rows written before the _gaia_user sentinel existed still sit
# under the workspace that wrote them until they are relocated.
_USER_ANCHORS = (
    "SELECT m.workspace, m.name, m.description, m.body "
    "FROM memory m "
    "WHERE m.type = 'user' AND m.class = 'anchor' AND m.deleted_at IS NULL "
    f"  AND {not_superseded('m')} "
    "  AND (? IS NULL OR COALESCE(m.audience, 'any') = ?) "
    "ORDER BY COALESCE(m.updated_at, '') DESC, m.name"
)


def user_anchor_rows(
    db_path: Path | None = None, *, audience: str | None = None,
) -> list[dict]:
    """The user's live ``type='user'`` anchors, only those addressed to ``audience`` when given."""
    try:
        con = _connect(db_path)
    except Exception:
        return []
    try:
        return [dict(r) for r in con.execute(_USER_ANCHORS, (audience, audience))]
    except Exception:
        return []
    finally:
        con.close()


_USER_MEMORY = (
    "SELECT m.workspace, m.name, m.description, m.body, m.kind, m.until, m.updated_at, m.surface "
    "FROM memory m "
    "WHERE m.owner_level = 'user' AND m.kind IN ('fact', 'preference') "
    "  AND m.class = 'anchor' AND m.deleted_at IS NULL "
    f"  AND {not_superseded('m')} "
    "ORDER BY COALESCE(m.updated_at, '') DESC, m.name"
)


def user_memory_rows(db_path: Path | None = None) -> list[dict]:
    """The user's live facts and preferences, freshest first, a preference only while its ``until`` holds."""
    try:
        con = _connect(db_path)
    except Exception:
        return []
    try:
        from gaia.store.memory_placement import until_holds

        return [dict(r) for r in con.execute(_USER_MEMORY) if until_holds(r["until"], con)]
    except Exception:
        return []
    finally:
        con.close()


_USER_TOOLS = (
    "SELECT m.workspace, m.name, m.description, m.body, m.kind, m.binary, m.replaces "
    "FROM memory m "
    "WHERE m.owner_level = 'user' AND m.kind = 'tool' AND m.deleted_at IS NULL "
    f"  AND {not_superseded('m')} "
    "ORDER BY m.binary"
)


def user_tool_rows(db_path: Path | None = None) -> list[dict]:
    """The user's live tool rows, by binary; ``[]`` on any error, which the alias reader takes as no alias."""
    try:
        con = _connect(db_path)
    except Exception:
        return []
    try:
        return [dict(r) for r in con.execute(_USER_TOOLS)]
    except Exception:
        return []
    finally:
        con.close()


_SCOPE_MEMORY = (
    "SELECT m.workspace, m.name, m.description, m.body, m.kind, m.until, m.updated_at, "
    "       m.owner_level, m.initiative, m.project_ref "
    "FROM memory m "
    "WHERE m.owner_level IN ('workspace', 'group', 'project') "
    "  AND m.kind IN ('preference', 'fact', 'lesson') "
    "  AND m.class = 'anchor' AND m.deleted_at IS NULL "
    f"  AND {not_superseded('m')} "
    "ORDER BY COALESCE(m.updated_at, '') DESC, m.name"
)


def scope_memory_rows(
    workspace: str | None,
    group_key: str | None,
    project_key: str | None,
    db_path: Path | None = None,
) -> list[dict]:
    """The live preferences, facts and lessons of a scope chain, each row stamped ``scope`` with the owner that holds it.

    A workspace row belongs by its ``workspace``; a group or project row by
    ``canonical_project_key`` of its ``initiative`` and ``project_ref``. A
    preference counts only while its ``until`` holds. Raises on a read error:
    ``[]`` means the chain holds no rows, and the caller reports a failure
    instead of showing it as an empty scope.
    """
    from gaia.store.memory_placement import until_holds
    from gaia.store.writer import canonical_project_key

    con = _connect(db_path)
    try:
        rows = []
        for r in con.execute(_SCOPE_MEMORY):
            key = canonical_project_key(r["project_ref"], r["initiative"])
            level = r["owner_level"]
            held = (
                (level == "workspace" and workspace and r["workspace"] == workspace)
                or (level == "group" and group_key and key == group_key)
                or (level == "project" and project_key and key == project_key)
            )
            if held and until_holds(r["until"], con):
                rows.append({**dict(r), "scope": level})
        return rows
    finally:
        con.close()


_LIVE_OWNED_ROWS = (
    "SELECT m.workspace, m.name, m.type, m.class, m.description, m.body, "
    "       m.initiative, m.updated_at "
    "FROM memory m "
    "WHERE m.deleted_at IS NULL AND (m.type = 'user' OR m.initiative IS NOT NULL) "
    f"  AND {not_superseded('m')} "
    "ORDER BY m.workspace, m.name"
)


def live_owned_memory_rows(db_path: Path | None = None) -> list[dict]:
    """Every live row no row supersedes that has an owner: the user, or a project key.

    Every workspace and every class, so a contradiction between a standing
    row and a forgotten log row is still visible. Raises on a DB error: the
    caller reports it instead of showing an empty corpus as a clean one.
    """
    con = _connect(db_path)
    try:
        return [dict(r) for r in con.execute(_LIVE_OWNED_ROWS)]
    finally:
        con.close()


def memory_counts_by_type(db_path: Path | None = None) -> dict[str, dict[str, int]]:
    """Undeleted curated rows of every workspace per type, split into ``live`` and ``superseded``."""
    con = _connect(db_path)
    try:
        rows = con.execute(
            "SELECT type, "
            f"      SUM(CASE WHEN {not_superseded()} THEN 1 ELSE 0 END) AS live, "
            f"      SUM(CASE WHEN {not_superseded()} THEN 0 ELSE 1 END) AS superseded "
            "FROM memory WHERE deleted_at IS NULL GROUP BY type ORDER BY type"
        ).fetchall()
        return {r["type"]: {"live": r["live"], "superseded": r["superseded"]} for r in rows}
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Duration / date parsing for --since / --until
# ---------------------------------------------------------------------------

_DURATION_RE = re.compile(r"^\s*(\d+)\s*([smhdw])\s*$", re.IGNORECASE)

_DURATION_DELTAS = {
    "s": lambda n: timedelta(seconds=n),
    "m": lambda n: timedelta(minutes=n),
    "h": lambda n: timedelta(hours=n),
    "d": lambda n: timedelta(days=n),
    "w": lambda n: timedelta(weeks=n),
}


def is_duration(value: str) -> bool:
    """True when ``value`` is a bare duration ("8h") rather than a date."""
    return bool(_DURATION_RE.match(value or ""))


def parse_when(value: str) -> str:
    """Normalize a ``--since`` / ``--until`` value to an ISO8601 UTC string.

    Accepts:
      * Duration: ``"24h"``, ``"7d"``, ``"30m"``, ``"2w"``, ``"45s"``.
        Interpreted as "now minus N units" (so ``--since=24h`` means the
        last 24 hours).
      * Date-only:   ``"2026-05-01"`` -> ``2026-05-01T00:00:00Z``.
      * Datetime:    ``"2026-05-01T10:00:00"`` (Z optional).

    Raises:
        ValueError: when the input matches none of the above.
    """
    if not value:
        raise ValueError("empty time value")
    s = value.strip()

    m = _DURATION_RE.match(s)
    if m:
        delta = _DURATION_DELTAS[m.group(2).lower()](int(m.group(1)))
        anchor = datetime.now(tz=timezone.utc) - delta
        return anchor.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Date-only YYYY-MM-DD
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return f"{s}T00:00:00Z"

    # Datetime: try fromisoformat (allow trailing Z)
    iso = s.rstrip("Z")
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ValueError(
            f"could not parse '{value}' as duration (e.g. '24h', '7d') "
            f"or date (YYYY-MM-DD / YYYY-MM-DDTHH:MM:SS)"
        ) from exc


# ---------------------------------------------------------------------------
# Per-surface query helpers
# ---------------------------------------------------------------------------

def _query_memory(
    con: sqlite3.Connection,
    *,
    workspace: str | None,
    since_iso: str | None,
    until_iso: str | None,
    type_filter: str | None,
    limit: int,
) -> list[dict]:
    where = []
    params: list[Any] = []
    if workspace:
        where.append("workspace = ?")
        params.append(workspace)
    if since_iso:
        where.append("COALESCE(updated_at, '') >= ?")
        params.append(since_iso)
    if until_iso:
        where.append("COALESCE(updated_at, '') <= ?")
        params.append(until_iso)
    if type_filter:
        where.append("type = ?")
        params.append(type_filter)

    # Tombstoned rows (deleted_at non-NULL) are soft-deleted: delete_memory()
    # stamps deleted_at instead of removing the row, so this filter keeps a
    # tombstone out of cross_surface_query.
    where.append("deleted_at IS NULL")

    sql = (
        "SELECT workspace, name, type, description, body, origin_session_id, "
        "updated_at "
        "FROM memory"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY COALESCE(updated_at, '') DESC LIMIT ?"
    params.append(limit)

    rows = con.execute(sql, params).fetchall()
    out = []
    for r in rows:
        d = {k: r[k] for k in r.keys()}
        desc = (d.get("description") or "").strip()
        body = (d.get("body") or "").strip().replace("\n", " ")
        if len(body) > 80:
            body = body[:77] + "..."
        summary_parts = [d["name"]]
        if desc:
            summary_parts.append(f"-- {desc}")
        elif body:
            summary_parts.append(f"-- {body}")
        out.append({
            "surface": "memory",
            "timestamp": d.get("updated_at") or "",
            "type": d.get("type") or "",
            "agent": None,
            "summary": " ".join(summary_parts),
            "raw": d,
        })
    return out


# Metric fields projected out of episodes.context_metrics when metrics=True.
# Each extraction COALESCEs the path nested under the "metrics" key of the JSON
# blob with the flat top-level one, so rows of either shape project the field.
_METRIC_JSON_FIELDS = (
    # (output column, json leaf path under $.metrics / $)
    ("compliance_score", "compliance_score.total"),
    ("compliance_grade", "compliance_score.grade"),
    ("input_tokens", "input_tokens"),
    ("cache_creation_tokens", "cache_creation_tokens"),
    ("cache_read_tokens", "cache_read_tokens"),
    ("output_tokens_real", "output_tokens_real"),
    ("duration_ms", "duration_ms"),
    ("tool_call_count", "tool_call_count"),
    ("api_call_count", "api_call_count"),
    ("model_used", "model_used"),
)

# Numeric metric fields summed by aggregate_metrics.
_METRIC_SUM_FIELDS = (
    "input_tokens",
    "cache_creation_tokens",
    "cache_read_tokens",
    "output_tokens_real",
    "tool_call_count",
    "api_call_count",
)


def _metric_select_columns() -> str:
    """Build the json_extract projection clause for --metrics queries."""
    cols = []
    for out_col, leaf in _METRIC_JSON_FIELDS:
        cols.append(
            f"COALESCE("
            f"json_extract(context_metrics, '$.metrics.{leaf}'), "
            f"json_extract(context_metrics, '$.{leaf}')"
            f") AS {out_col}"
        )
    return ", ".join(cols)


def _query_episodes(
    con: sqlite3.Connection,
    *,
    workspace: str | None,
    since_iso: str | None,
    until_iso: str | None,
    type_filter: str | None,
    agent_filter: str | None,
    failed: bool,
    limit: int,
    metrics: bool = False,
) -> list[dict]:
    where = []
    params: list[Any] = []
    if workspace:
        scope = workspace_scope(con, workspace)
        where.append(f"workspace IN ({','.join('?' * len(scope))})")
        params.extend(scope)
    if since_iso:
        where.append("timestamp >= ?")
        params.append(since_iso)
    if until_iso:
        where.append("timestamp <= ?")
        params.append(until_iso)
    if type_filter:
        where.append("type = ?")
        params.append(type_filter)
    if agent_filter:
        where.append("agent = ?")
        params.append(agent_filter)
    if failed:
        # plan_status BLOCKED / NEEDS_INPUT or non-success outcome
        where.append(
            "(plan_status IN ('BLOCKED', 'NEEDS_INPUT') "
            "OR (outcome IS NOT NULL AND outcome NOT IN ('success', '')))"
        )
    if metrics:
        # Only rows that actually carry a metrics blob can project fields.
        where.append("context_metrics IS NOT NULL")

    base_cols = (
        "episode_id, workspace, timestamp, session_id, task_id, agent, "
        "type, title, plan_status, outcome, exit_code, duration_seconds"
    )
    if metrics:
        sql = f"SELECT {base_cols}, {_metric_select_columns()} FROM episodes"
    else:
        sql = f"SELECT {base_cols} FROM episodes"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY timestamp DESC LIMIT ?"
    params.append(limit)

    rows = con.execute(sql, params).fetchall()
    out = []
    for r in rows:
        d = {k: r[k] for k in r.keys()}
        title = (d.get("title") or "").strip()
        ps = d.get("plan_status") or ""
        oc = d.get("outcome") or ""
        bits = [title or d.get("episode_id", "")]
        if metrics:
            # Metrics view: lead with the projected metric fields.
            mtail = []
            cs = d.get("compliance_score")
            if cs is not None:
                grade = d.get("compliance_grade") or ""
                mtail.append(f"compliance={cs}{('/' + grade) if grade else ''}")
            it = d.get("input_tokens")
            ot = d.get("output_tokens_real")
            if it is not None or ot is not None:
                mtail.append(f"tok in={it if it is not None else '?'} out_real={ot if ot is not None else '?'}")
            model = d.get("model_used")
            if model:
                mtail.append(f"model={model}")
            if mtail:
                bits.append("[" + ", ".join(mtail) + "]")
        else:
            tail = []
            if ps:
                tail.append(f"plan_status={ps}")
            if oc and oc != ps:
                tail.append(f"outcome={oc}")
            if tail:
                bits.append("[" + ", ".join(tail) + "]")
        out.append({
            "surface": "episodes",
            "timestamp": d.get("timestamp") or "",
            "type": d.get("type") or "",
            "agent": d.get("agent"),
            "summary": " ".join(bits),
            "raw": d,
        })
    return out


def _query_harness_events(
    con: sqlite3.Connection,
    *,
    workspace: str | None,
    since_iso: str | None,
    until_iso: str | None,
    type_filter: str | None,
    agent_filter: str | None,
    command_like: str | None,
    failed: bool,
    limit: int,
) -> list[dict]:
    where = []
    params: list[Any] = []
    if workspace:
        scope = workspace_scope(con, workspace)
        where.append(f"(workspace IN ({','.join('?' * len(scope))}) OR workspace IS NULL)")
        params.extend(scope)
    if since_iso:
        where.append("ts >= ?")
        params.append(since_iso)
    if until_iso:
        where.append("ts <= ?")
        params.append(until_iso)
    if type_filter:
        where.append("type = ?")
        params.append(type_filter)
    if agent_filter:
        where.append("agent = ?")
        params.append(agent_filter)
    if command_like:
        # The command line is captured in the `result` field for
        # command.executed events (e.g. "ok: git push ..."). Filter via
        # SQL LIKE on result.
        where.append("result LIKE ?")
        params.append(command_like)
    if failed:
        # For harness_events, "failed" maps to severity=error or a result
        # string starting with 'fail'/'error'; payload exit_code is not read.
        where.append(
            "(severity = 'error' OR result LIKE 'fail%' OR result LIKE 'error%')"
        )

    sql = (
        "SELECT id, workspace, ts, type, source, agent, result, severity, payload "
        "FROM harness_events"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY ts DESC LIMIT ?"
    params.append(limit)

    rows = con.execute(sql, params).fetchall()
    out = []
    for r in rows:
        d = {k: r[k] for k in r.keys()}
        result = (d.get("result") or "").strip().replace("\n", " ")
        if len(result) > 80:
            result = result[:77] + "..."
        bits = []
        sev = d.get("severity") or ""
        if sev and sev != "info":
            bits.append(f"({sev})")
        if result:
            bits.append(result)
        out.append({
            "surface": "harness_events",
            "timestamp": d.get("ts") or "",
            "type": d.get("type") or "",
            "agent": d.get("agent") or None,
            "summary": " ".join(bits) or f"id={d.get('id')}",
            "raw": d,
        })
    return out


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

VALID_SURFACES = ("memory", "episodes", "harness_events", "all")
VALID_GROUP_BY = ("surface", "agent", "type", "day")


def _highlight_snippet(
    text: str,
    needle: str,
    *,
    radius: int = 60,
    max_snippets: int = 3,
) -> str:
    """Return a summary string with up to N fragments highlighting ``needle``.

    Pipe-safe: wraps matches with ``[..]`` brackets (no ANSI). Returns the
    original ``text`` (truncated) when the needle is empty or absent.
    """
    if not text:
        return ""
    if not needle:
        return text[:160] + ("..." if len(text) > 160 else "")

    flat = text.replace("\n", " ")
    needle_lc = needle.lower()
    flat_lc = flat.lower()
    pos = 0
    fragments: list[str] = []
    while len(fragments) < max_snippets:
        idx = flat_lc.find(needle_lc, pos)
        if idx < 0:
            break
        start = max(0, idx - radius)
        end = min(len(flat), idx + len(needle) + radius)
        prefix = "..." if start > 0 else ""
        suffix = "..." if end < len(flat) else ""
        slice_ = flat[start:idx] + "[" + flat[idx:idx + len(needle)] + "]" + flat[idx + len(needle):end]
        fragments.append(f"{prefix}{slice_}{suffix}")
        pos = idx + len(needle)
    if not fragments:
        return flat[:160] + ("..." if len(flat) > 160 else "")
    return " | ".join(fragments)


def _extract_text_needle(
    *,
    type_filter: str | None,
    agent_filter: str | None,
    command_like: str | None,
) -> str:
    """Pick the textual filter (if any) used to drive snippet highlighting.

    Priority: command_like (stripped of '%') > type_filter > agent_filter.
    Returns ``""`` when no textual filter applies.
    """
    if command_like:
        return command_like.replace("%", "").strip()
    if type_filter:
        return type_filter.strip()
    if agent_filter:
        return agent_filter.strip()
    return ""


def _row_text_for_snippet(row: dict) -> str:
    """Pick the textual field for snippet rendering by surface."""
    surface = row.get("surface")
    raw = row.get("raw") or {}
    if surface == "memory":
        body = raw.get("body") or ""
        desc = raw.get("description") or ""
        return f"{desc}\n{body}".strip() if (desc or body) else (row.get("summary") or "")
    if surface == "episodes":
        return raw.get("title") or row.get("summary") or ""
    if surface == "harness_events":
        return raw.get("result") or row.get("summary") or ""
    return row.get("summary") or ""


def _truncate_day(ts: str | None) -> str:
    """Return the YYYY-MM-DD prefix of an ISO timestamp, or '' if missing."""
    if not ts:
        return ""
    return ts[:10]


def group_and_count(
    rows: list[dict],
    *,
    group_by: str | None,
) -> list[dict]:
    """Aggregate rows into ``{group, count}`` pairs.

    When ``group_by`` is ``None`` the function returns a single
    ``[{"count": N}]`` row -- equivalent to ``--count`` without grouping.
    Group order is descending count, ties broken alphabetically.
    """
    if not group_by:
        return [{"count": len(rows)}]
    if group_by not in VALID_GROUP_BY:
        raise ValueError(
            f"invalid group_by '{group_by}'; must be one of {list(VALID_GROUP_BY)}"
        )

    buckets: dict[str, int] = {}
    for r in rows:
        if group_by == "day":
            key = _truncate_day(r.get("timestamp"))
        else:
            key = r.get(group_by) or ""
        buckets[key] = buckets.get(key, 0) + 1

    out = [{group_by: k, "count": v} for k, v in buckets.items()]
    out.sort(key=lambda d: (-d["count"], d.get(group_by) or ""))
    return out


def aggregate_metrics(
    rows: list[dict],
    *,
    group_by: str | None,
) -> list[dict]:
    """Roll up ``--metrics`` episode rows into per-group summaries.

    Each output bucket carries ``count``, ``avg_compliance_score`` (over rows
    that have one), ``avg_duration_ms``, and the sum of every field in
    ``_METRIC_SUM_FIELDS``. When ``group_by`` is ``None`` a single ``(all)``
    bucket is returned. Reuses the same ``VALID_GROUP_BY`` keys as
    :func:`group_and_count`; metric values are read from each row's ``raw``.
    Group order is descending count, ties broken alphabetically.
    """
    if group_by and group_by not in VALID_GROUP_BY:
        raise ValueError(
            f"invalid group_by '{group_by}'; must be one of {list(VALID_GROUP_BY)}"
        )

    buckets: dict[str, dict] = {}
    for r in rows:
        raw = r.get("raw") or {}
        if group_by is None:
            key = "(all)"
        elif group_by == "day":
            key = _truncate_day(r.get("timestamp"))
        elif group_by == "surface":
            key = r.get("surface") or ""
        else:
            key = r.get(group_by) or raw.get(group_by) or ""

        b = buckets.get(key)
        if b is None:
            b = {
                "count": 0,
                "compliance_sum": 0.0,
                "compliance_n": 0,
                "duration_sum": 0.0,
                "duration_n": 0,
            }
            for f in _METRIC_SUM_FIELDS:
                b[f] = 0
            buckets[key] = b

        b["count"] += 1
        cs = raw.get("compliance_score")
        if isinstance(cs, (int, float)):
            b["compliance_sum"] += cs
            b["compliance_n"] += 1
        dm = raw.get("duration_ms")
        if isinstance(dm, (int, float)):
            b["duration_sum"] += dm
            b["duration_n"] += 1
        for f in _METRIC_SUM_FIELDS:
            v = raw.get(f)
            if isinstance(v, (int, float)):
                b[f] += v

    out = []
    for key, b in buckets.items():
        row = {
            "count": b["count"],
            "avg_compliance_score": (
                round(b["compliance_sum"] / b["compliance_n"], 1)
                if b["compliance_n"] else None
            ),
            "avg_duration_ms": (
                round(b["duration_sum"] / b["duration_n"])
                if b["duration_n"] else None
            ),
        }
        for f in _METRIC_SUM_FIELDS:
            row[f] = b[f]
        if group_by:
            row[group_by] = key
        out.append(row)

    out.sort(key=lambda d: (-d["count"], str(d.get(group_by) if group_by else "")))
    return out


def cross_surface_query(
    *,
    surface: str = "all",
    workspace: str | None = None,
    since: str | None = None,
    until: str | None = None,
    last: int = 20,
    type: str | None = None,
    agent: str | None = None,
    command_like: str | None = None,
    failed: bool = False,
    metrics: bool = False,
    db_path: Path | None = None,
) -> list[dict]:
    """Run a cross-surface analytical query against the substrate.

    Each surface is queried independently with the filters that apply to it,
    then results are merged (newest first by ``timestamp``) and capped at
    ``last`` per surface (NOT globally -- callers wanting a global cap can
    slice the returned list).

    Args:
        surface:       ``memory`` | ``episodes`` | ``harness_events`` | ``all``.
        workspace:     Filter by workspace name; episodes and harness_events
                       also match its retire aliases.
        since:         Lower bound for timestamps -- duration ('24h') or
                       date ('2026-05-01'). See :func:`parse_when`.
        until:         Upper bound for timestamps -- same format as ``since``.
        last:          Per-surface row limit (default 20).
        type:          Filter by type column (memory.type, episodes.type,
                       harness_events.type).
        agent:         Filter by agent column (episodes / harness_events).
                       Has no effect on ``memory`` surface.
        command_like:  SQL LIKE pattern matched against
                       ``harness_events.result`` (where command lines are
                       captured for command.executed events). Other surfaces
                       ignore this filter.
        failed:        When True, restrict to failure-y rows
                       (episodes: plan_status IN BLOCKED/NEEDS_INPUT or
                       outcome != success; harness_events: severity=error or
                       result starting with fail/error). Memory surface
                       has no notion of "failed" -- ignored there.
        metrics:       When True, the episodes surface projects the per-turn
                       telemetry stored in ``episodes.context_metrics``
                       (compliance_score, token counts, duration_ms,
                       tool/api call counts, model_used) via json_extract.
                       Only affects the episodes surface. Pair with
                       :func:`aggregate_metrics` for per-agent/-surface
                       rollups.
        db_path:       Optional explicit substrate path (tests).

    Returns:
        Normalized list of dicts, each with keys
        ``surface, timestamp, type, agent, summary, raw``.
    """
    if surface not in VALID_SURFACES:
        raise ValueError(
            f"invalid surface '{surface}'; must be one of {list(VALID_SURFACES)}"
        )

    since_iso = parse_when(since) if since else None
    until_iso = parse_when(until) if until else None

    con = _connect(db_path)
    try:
        results: list[dict] = []
        if surface in ("memory", "all"):
            results.extend(_query_memory(
                con,
                workspace=workspace,
                since_iso=since_iso,
                until_iso=until_iso,
                type_filter=type,
                limit=last,
            ))
        if surface in ("episodes", "all"):
            results.extend(_query_episodes(
                con,
                workspace=workspace,
                since_iso=since_iso,
                until_iso=until_iso,
                type_filter=type,
                agent_filter=agent,
                failed=failed,
                limit=last,
                metrics=metrics,
            ))
        if surface in ("harness_events", "all"):
            results.extend(_query_harness_events(
                con,
                workspace=workspace,
                since_iso=since_iso,
                until_iso=until_iso,
                type_filter=type,
                agent_filter=agent,
                command_like=command_like,
                failed=failed,
                limit=last,
            ))
    finally:
        con.close()

    # Sort merged result newest-first by timestamp string (ISO8601 sorts
    # lexicographically). Empty timestamps sink to the bottom.
    results.sort(key=lambda r: r.get("timestamp") or "", reverse=True)
    return results


# ---------------------------------------------------------------------------
# Defect triage -- row-level reads across the two defect channels
# ---------------------------------------------------------------------------
#
# These readers return one row per defect, never an aggregate.
#
# A defect reaches the substrate through two channels that cannot be merged
# at the storage layer, so they are merged here:
#
#   subagent (episode_anomalies)
#       The raw defect floor. Every anomaly the runtime infers about a
#       subagent turn, plus the ``agent_reported_defect`` rows a subagent
#       states itself. Rows hang off an episode (FK -> episodes.episode_id),
#       which is where the agent name lives; agent-reported rows also carry
#       it inside the JSON payload, so the reader coalesces both.
#
#   orchestrator (harness_events)
#       Failures observed from OUTSIDE a subagent turn -- a dispatch that
#       ends in a harness cut is the first of them. These can never become
#       ``episode_anomalies`` rows: the cut turn never reached SubagentStop,
#       so no episode exists to satisfy the foreign key, and minting a
#       synthetic one to hang the row off would fabricate a turn that never
#       happened.
#
# Inclusion on the orchestrator side is by SEVERITY, not by an enumerated
# list of event types: ``harness_events`` is the harness's own observation
# log, and a row it grades above ``info`` is by construction an abnormality
# it observed. Enumerating the types instead would make every new observation
# channel invisible here until someone remembered to extend the list.

DEFECT_ORIGINS = ("subagent", "orchestrator", "all")

# harness_events severities that mark ordinary telemetry rather than a defect.
# Everything else (warning / error / critical) is a defect for triage purposes.
NON_DEFECT_EVENT_SEVERITIES = ("info", "debug")

# episode_anomalies.payload is free-form JSON. json_extract raises on a
# malformed blob, which would fail the whole query for one bad row, so every
# extraction is guarded by json_valid.
_ANOMALY_AGENT_SQL = (
    "COALESCE(e.agent, CASE WHEN json_valid(ea.payload) "
    "THEN json_extract(ea.payload, '$.agent') END)"
)


def _query_subagent_defects(
    con: sqlite3.Connection,
    *,
    workspace: str | None,
    since_iso: str | None,
    until_iso: str | None,
    type_filter: str | None,
    severity_filter: str | None,
    agent_filter: str | None,
    limit: int,
) -> list[dict]:
    """One row per ``episode_anomalies`` row, agent resolved via its episode."""
    where: list[str] = []
    params: list[Any] = []
    if workspace:
        scope = workspace_scope(con, workspace)
        where.append(f"ea.workspace IN ({','.join('?' * len(scope))})")
        params.extend(scope)
    if since_iso:
        where.append("ea.timestamp >= ?")
        params.append(since_iso)
    if until_iso:
        where.append("ea.timestamp <= ?")
        params.append(until_iso)
    if type_filter:
        where.append("ea.type = ?")
        params.append(type_filter)
    if severity_filter:
        where.append("LOWER(COALESCE(ea.severity, '')) = ?")
        params.append(severity_filter.lower())
    if agent_filter:
        where.append(f"{_ANOMALY_AGENT_SQL} = ?")
        params.append(agent_filter)

    sql = (
        "SELECT ea.id AS id, ea.episode_id AS episode_id, ea.workspace AS workspace, "
        "ea.timestamp AS timestamp, ea.type AS type, ea.severity AS severity, "
        f"ea.message AS message, {_ANOMALY_AGENT_SQL} AS agent "
        "FROM episode_anomalies ea "
        "LEFT JOIN episodes e ON e.episode_id = ea.episode_id"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY ea.timestamp DESC, ea.id DESC LIMIT ?"
    params.append(limit)

    out = []
    for r in con.execute(sql, params).fetchall():
        d = {k: r[k] for k in r.keys()}
        out.append({
            "origin": "subagent",
            "id": d["id"],
            "timestamp": d["timestamp"] or "",
            "type": d["type"] or "",
            "severity": d["severity"] or "",
            "agent": d["agent"] or None,
            "workspace": d["workspace"],
            "message": (d["message"] or "").replace("\n", " ").strip(),
            "source": d["episode_id"],
        })
    return out


def _query_orchestrator_defects(
    con: sqlite3.Connection,
    *,
    workspace: str | None,
    since_iso: str | None,
    until_iso: str | None,
    type_filter: str | None,
    severity_filter: str | None,
    agent_filter: str | None,
    limit: int,
) -> list[dict]:
    """One row per abnormal ``harness_events`` row (severity above info)."""
    placeholders = ", ".join("?" for _ in NON_DEFECT_EVENT_SEVERITIES)
    where: list[str] = [
        f"LOWER(COALESCE(severity, 'info')) NOT IN ({placeholders})",
    ]
    params: list[Any] = list(NON_DEFECT_EVENT_SEVERITIES)
    if workspace:
        scope = workspace_scope(con, workspace)
        where.append(f"(workspace IN ({','.join('?' * len(scope))}) OR workspace IS NULL)")
        params.extend(scope)
    if since_iso:
        where.append("ts >= ?")
        params.append(since_iso)
    if until_iso:
        where.append("ts <= ?")
        params.append(until_iso)
    if type_filter:
        where.append("type = ?")
        params.append(type_filter)
    if severity_filter:
        where.append("LOWER(COALESCE(severity, '')) = ?")
        params.append(severity_filter.lower())
    if agent_filter:
        where.append("agent = ?")
        params.append(agent_filter)

    sql = (
        "SELECT id, workspace, ts, type, source, agent, result, severity "
        "FROM harness_events WHERE " + " AND ".join(where) +
        " ORDER BY ts DESC, id DESC LIMIT ?"
    )
    params.append(limit)

    out = []
    for r in con.execute(sql, params).fetchall():
        d = {k: r[k] for k in r.keys()}
        out.append({
            "origin": "orchestrator",
            "id": d["id"],
            "timestamp": d["ts"] or "",
            "type": d["type"] or "",
            "severity": d["severity"] or "",
            "agent": d["agent"] or None,
            "workspace": d["workspace"],
            "message": (d["result"] or "").replace("\n", " ").strip(),
            "source": d["source"],
        })
    return out


def read_defects(
    *,
    origin: str = "all",
    workspace: str | None = None,
    since: str | None = None,
    until: str | None = None,
    type: str | None = None,
    severity: str | None = None,
    agent: str | None = None,
    limit: int = 20,
    db_path: Path | None = None,
) -> list[dict]:
    """Return individual defect rows, newest first, across both channels.

    Args:
        origin:    ``subagent`` | ``orchestrator`` | ``all`` (default).
        workspace: Workspace identity. ``None`` means every workspace.
        since:     Lower time bound -- duration ('24h', '7d') or ISO date.
        until:     Upper time bound -- same format as ``since``.
        type:      Exact match on the defect type (``skipped_verification``,
                   ``agent_reported_defect``, ``agent.cut``, ...).
        severity:  Exact, case-insensitive match on severity.
        agent:     Exact match on the agent the defect is attributed to.
        limit:     Per-channel row cap, applied in SQL before the merge.
        db_path:   Optional explicit substrate path (tests).

    Returns:
        List of dicts sharing one shape across both channels: ``origin, id,
        timestamp, type, severity, agent, workspace, message, source``.

    Raises:
        ValueError: when ``origin`` is not one of :data:`DEFECT_ORIGINS`.
    """
    if origin not in DEFECT_ORIGINS:
        raise ValueError(
            f"invalid origin '{origin}'; must be one of {list(DEFECT_ORIGINS)}"
        )

    since_iso = parse_when(since) if since else None
    until_iso = parse_when(until) if until else None

    con = _connect(db_path)
    try:
        rows: list[dict] = []
        if origin in ("subagent", "all"):
            rows.extend(_query_subagent_defects(
                con,
                workspace=workspace,
                since_iso=since_iso,
                until_iso=until_iso,
                type_filter=type,
                severity_filter=severity,
                agent_filter=agent,
                limit=limit,
            ))
        if origin in ("orchestrator", "all"):
            rows.extend(_query_orchestrator_defects(
                con,
                workspace=workspace,
                since_iso=since_iso,
                until_iso=until_iso,
                type_filter=type,
                severity_filter=severity,
                agent_filter=agent,
                limit=limit,
            ))
    finally:
        con.close()

    rows.sort(key=lambda r: (r.get("timestamp") or "", r.get("id") or 0), reverse=True)
    return rows


# ---------------------------------------------------------------------------
# Episodic FTS5 search -- canonical reader over episodes_fts in gaia.db
# ---------------------------------------------------------------------------
#
# episodes_fts is a content-linked FTS5 table (content='episodes') kept in
# sync by INSERT/UPDATE/DELETE triggers declared in schema.sql. This is the
# single canonical full-text index over episodic memory; the ``gaia memory
# search`` CLI and the context injector (tools/context/context_provider.py)
# both read it through the two helpers below.


def sanitize_episodes_fts_query(query: str) -> str:
    """Turn a free-text string into an FTS5-safe prefix query.

    Each whitespace-delimited word becomes a prefix term (``word*``) so that
    "approval" matches "approvals"/"approving". Hyphens are treated as token
    separators (FTS5 strips them at index time), and characters that would
    break FTS5 MATCH syntax (quotes, stray ``*``) are removed. An empty or
    whitespace-only input yields an empty string, which callers use to skip
    the query entirely.
    """
    query = (query or "").replace("-", " ")
    words = query.split()
    safe = [w.replace('"', "").replace("'", "").strip("*") for w in words if w]
    return " ".join(w + "*" for w in safe if w)


def search_episodes_fts(
    query: str,
    *,
    workspace: str | None = None,
    limit: int = 10,
    db_path: Path | None = None,
) -> list[dict]:
    """FTS5 search over ``episodes_fts`` in gaia.db.

    Returns a list of episode dicts (all columns of the matched ``episodes``
    row) enriched with an ``fts_rank`` field (bm25 rank; lower = more
    relevant). Results are ordered by rank. When ``workspace`` is given the
    match is restricted to it and its retire aliases.

    Fails safe: any import/DB/MATCH error yields an empty list so callers
    (CLI search, context injection) never block on a search failure. The
    ``query`` is passed to MATCH verbatim -- callers wanting prefix/free-text
    behaviour should pre-process it with :func:`sanitize_episodes_fts_query`.
    """
    if not query or not query.strip():
        return []
    try:
        con = _connect(db_path)
    except Exception:
        return []
    try:
        if workspace:
            scope = workspace_scope(con, workspace)
            rows = con.execute(
                "SELECT e.*, rank AS fts_rank "
                "FROM episodes_fts "
                "JOIN episodes e ON e.rowid = episodes_fts.rowid "
                f"WHERE episodes_fts MATCH ? AND e.workspace IN ({','.join('?' * len(scope))}) "
                "ORDER BY rank "
                "LIMIT ?",
                (query, *scope, limit),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT e.*, rank AS fts_rank "
                "FROM episodes_fts "
                "JOIN episodes e ON e.rowid = episodes_fts.rowid "
                "WHERE episodes_fts MATCH ? "
                "ORDER BY rank "
                "LIMIT ?",
                (query, limit),
            ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Curated-memory lineage / history reads (the READ layer for memory history)
# ---------------------------------------------------------------------------
#
# These helpers back `gaia memory show --links|--history` and `gaia memory
# story <slug>`. They are strictly READ-ONLY and batch-oriented: every access
# over a set of memory slugs is a single IN-list query per direction, never one
# query per node (no N+1). The access patterns are index-aligned:
#   * memory_links src side -> memory_links_src(workspace, src_name)
#   * memory_links dst side -> idx_memory_links_dst_kind(workspace, dst_name, kind)
#   * memory_history        -> idx_memory_history_workspace_name(workspace, name)
#   * memory final state    -> PK (workspace, name)
#
# NOTE on approximate birth: `memory.created_at` exists since v50 but is
# forward-only -- it is NULL on every row that predates that migration, which is
# most of the corpus. A node's "birth" is therefore still APPROXIMATED as the
# earliest trace we can observe (its first memory_history row or its first
# memory_links edge), and timeline birth events stay flagged ``approximate=True``.
# Substituting the column would date pre-v50 nodes as unborn rather than unknown.

_MEMORY_LINEAGE_MAX_DEPTH = 5


def _ro_connect(db_path: Path | None = None) -> sqlite3.Connection:
    """A read-only view onto the substrate.

    Reuses the shared ``_connect`` (which lazily bootstraps the schema on a
    fresh DB), then flips ``PRAGMA query_only = ON`` so every statement issued
    afterwards is guaranteed side-effect free. Bootstrap runs INSIDE ``_connect``
    before the pragma, so a brand-new DB still materializes correctly while the
    caller's queries can only read. This is the read-only mode the repo pattern
    permits without breaking the lazy-bootstrap contract.
    """
    con = _connect(db_path)
    try:
        con.execute("PRAGMA query_only = ON")
    except Exception:
        # query_only is available on every SQLite we ship against; if a build
        # lacks it, fall back to the SELECT-only discipline of this module.
        pass
    return con


def latest_session_event_type(
    session_id: str, event_types: tuple[str, ...], db_path: Path | None = None,
) -> str | None:
    """The newest of ``event_types`` in ``harness_events`` whose payload names ``session_id``."""
    marks = ",".join("?" * len(event_types))
    con = _ro_connect(db_path)
    try:
        row = con.execute(
            f"SELECT type FROM harness_events WHERE type IN ({marks}) "
            "AND json_extract(payload, '$.session_id') = ? ORDER BY id DESC LIMIT 1",
            (*event_types, session_id),
        ).fetchone()
    finally:
        con.close()
    return row[0] if row else None


def _dedup_preserve(names) -> list[str]:
    """De-duplicate ``names`` preserving first-seen order, dropping falsy."""
    return list(dict.fromkeys(n for n in names if n))


def get_memory_class_status(
    workspace: str,
    name: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Return ``{'class':..., 'status':...}`` for one curated memory row.

    Read-only. This exists to fill the ``gaia memory show --json`` gap: the
    writer's ``get_memory`` projects neither column, so the CLI enriches its
    row with this. Returns ``{'class': None, 'status': None}`` when the row is
    absent (the caller has already resolved existence via ``get_memory``).
    """
    con = _ro_connect(db_path)
    try:
        row = con.execute(
            "SELECT class, status FROM memory WHERE workspace = ? AND name = ?",
            (workspace, name),
        ).fetchone()
        if row is None:
            return {"class": None, "status": None}
        return {"class": row["class"], "status": row["status"]}
    finally:
        con.close()


_LINK_COLUMNS = (
    "src_name, dst_name, kind, created_at, workspace AS src_workspace, "
    "COALESCE(dst_workspace, workspace) AS dst_workspace"
)


def _links_from(con: sqlite3.Connection, workspace: str, names: list[str]) -> list:
    """Edges whose src is one of ``names`` in ``workspace``."""
    ph = ",".join("?" * len(names))
    return con.execute(
        f"SELECT {_LINK_COLUMNS} FROM memory_links "
        f"WHERE workspace = ? AND src_name IN ({ph})",
        [workspace, *names],
    ).fetchall()


def _links_into(con: sqlite3.Connection, workspace: str, names: list[str]) -> list:
    """Edges whose dst is one of ``names`` in ``workspace``, whichever workspace stores the edge."""
    ph = ",".join("?" * len(names))
    return con.execute(
        f"SELECT {_LINK_COLUMNS} FROM memory_links "
        f"WHERE dst_name IN ({ph}) "
        f"AND ((dst_workspace IS NULL AND workspace = ?) OR dst_workspace = ?)",
        [*names, workspace, workspace],
    ).fetchall()


def memory_links_for(
    workspace: str,
    names,
    *,
    db_path: Path | None = None,
) -> list[dict]:
    """Batch-load every ``memory_links`` edge that touches any of ``names``.

    Two IN-list queries (outgoing on src, incoming on dst -- an incoming
    edge may be stored under another owner's workspace), merged and
    de-duplicated by ``(src_name, dst_name, kind)``. Never one query per node.
    Each edge dict: ``{src_name, dst_name, kind, created_at}``.
    """
    names = _dedup_preserve(names)
    if not names:
        return []
    con = _ro_connect(db_path)
    try:
        out_rows = _links_from(con, workspace, names)
        in_rows = _links_into(con, workspace, names)
    finally:
        con.close()
    edges: list[dict] = []
    seen: set = set()
    for r in list(out_rows) + list(in_rows):
        key = (r["src_name"], r["dst_name"], r["kind"])
        if key in seen:
            continue
        seen.add(key)
        edges.append({
            "src_name": r["src_name"],
            "dst_name": r["dst_name"],
            "kind": r["kind"],
            "created_at": r["created_at"],
        })
    return edges


def memory_history_for(
    workspace: str,
    names,
    *,
    db_path: Path | None = None,
) -> list[dict]:
    """Batch-load ``memory_history`` rows for a set of slugs, oldest first.

    One IN-list query over ``idx_memory_history_workspace_name``. Ordered by
    ``(changed_at, id)`` so ties within the same second keep insertion order.
    Bodies ARE returned (callers compute size deltas, then discard) -- the CLI
    is responsible for not dumping full bodies by default.
    """
    names = _dedup_preserve(names)
    if not names:
        return []
    con = _ro_connect(db_path)
    try:
        ph = ",".join("?" * len(names))
        rows = con.execute(
            f"SELECT id, name, changed_at, "
            f"       before_body, after_body, "
            f"       before_status, after_status, "
            f"       before_type, after_type, "
            f"       before_description, after_description, "
            f"       before_workspace, after_workspace, "
            f"       before_name, after_name, "
            f"       before_class, after_class, "
            f"       before_project_ref, after_project_ref, "
            f"       before_initiative, after_initiative, "
            f"       before_deleted_at, after_deleted_at "
            f"FROM memory_history "
            f"WHERE workspace = ? AND name IN ({ph}) "
            f"ORDER BY changed_at, id",
            [workspace, *names],
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


def _role_for_edge(kind: str, direction: str) -> str:
    """Map an edge (kind + discovery direction) to the neighbour's tree role.

    ``direction`` is relative to the frontier node that discovered the
    neighbour: ``out`` means frontier=src / neighbour=dst; ``in`` means
    frontier=dst / neighbour=src.
    """
    table = {
        ("supersedes", "out"): "superseded",       # neighbour is the older, replaced row
        ("supersedes", "in"): "successor",         # neighbour replaces the frontier row
        ("graduated_to", "out"): "graduation_target",
        ("graduated_to", "in"): "graduated_thread",
        ("derived_from", "out"): "source",         # neighbour is what we derived from
        ("derived_from", "in"): "derivative",
        ("relates_to", "out"): "related",
        ("relates_to", "in"): "related",
    }
    return table.get((kind, direction), "related")


def memory_lineage(
    workspace: str,
    slug: str,
    *,
    max_depth: int = _MEMORY_LINEAGE_MAX_DEPTH,
    db_path: Path | None = None,
) -> dict:
    """BFS the ``memory_links`` graph from ``slug`` in BOTH directions.

    Uses a visited-set (cycle-safe) and stops after ``max_depth`` hops. At each
    depth level it issues TWO batch queries (outgoing over the frontier
    IN-list, incoming over the frontier IN-list) per workspace the frontier
    spans -- never one per node. A link across owners carries the walk into
    the other end's workspace, which ``home`` records per node.

    Returns::

        {
            "seed":   slug,
            "nodes":  [name, ...],            # sorted, includes seed
            "depth":  {name: hop_count},
            "role":   {name: role_label},     # seed -> "queried"
            "home":   {name: workspace},
            "edges":  [{src_name, dst_name, kind, created_at}, ...],
        }
    """
    con = _ro_connect(db_path)
    try:
        visited = {slug}
        depth = {slug: 0}
        role = {slug: "queried"}
        home = {slug: workspace}
        edges: list[dict] = []
        edge_seen: set = set()
        frontier = [slug]
        hop = 0
        while frontier and hop < max_depth:
            found: list[tuple] = []
            for frontier_workspace in dict.fromkeys(home[n] for n in frontier):
                names = [n for n in frontier if home[n] == frontier_workspace]
                found += [(x, "out") for x in _links_from(con, frontier_workspace, names)]
                found += [(x, "in") for x in _links_into(con, frontier_workspace, names)]
            next_frontier: list[str] = []
            for r, direction in found:
                key = (r["src_name"], r["dst_name"], r["kind"])
                if key not in edge_seen:
                    edge_seen.add(key)
                    edges.append({
                        "src_name": r["src_name"],
                        "dst_name": r["dst_name"],
                        "kind": r["kind"],
                        "created_at": r["created_at"],
                    })
                end = "dst" if direction == "out" else "src"
                neighbor = r[f"{end}_name"]
                if neighbor not in visited:
                    visited.add(neighbor)
                    depth[neighbor] = hop + 1
                    role[neighbor] = _role_for_edge(r["kind"], direction)
                    home[neighbor] = r[f"{end}_workspace"]
                    next_frontier.append(neighbor)
            frontier = next_frontier
            hop += 1
    finally:
        con.close()
    return {
        "seed": slug,
        "nodes": sorted(visited),
        "depth": depth,
        "role": role,
        "home": home,
        "edges": edges,
    }


def memory_final_states(
    workspace: str,
    names,
    roles: dict | None = None,
    *,
    db_path: Path | None = None,
) -> list[dict]:
    """Batch-load the CURRENT state of each node (one IN-list query over PK).

    Each dict: ``{name, class, status, type, description, updated_at,
    deleted_at, present, role}``. ``present`` is False for a node that appears
    in the lineage graph but whose ``memory`` row no longer exists (e.g. a
    hard-deleted endpoint of an edge). ``role`` comes from ``roles`` (the
    lineage role map) when supplied.
    """
    names = _dedup_preserve(names)
    roles = roles or {}
    if not names:
        return []
    con = _ro_connect(db_path)
    try:
        ph = ",".join("?" * len(names))
        rows = con.execute(
            f"SELECT name, class, status, type, description, updated_at, "
            f"       deleted_at "
            f"FROM memory WHERE workspace = ? AND name IN ({ph})",
            [workspace, *names],
        ).fetchall()
    finally:
        con.close()
    found = {r["name"]: dict(r) for r in rows}
    out: list[dict] = []
    for n in names:
        r = found.get(n)
        out.append({
            "name": n,
            "class": r["class"] if r else None,
            "status": r["status"] if r else None,
            "type": r["type"] if r else None,
            "description": r["description"] if r else None,
            "updated_at": r["updated_at"] if r else None,
            "deleted_at": r["deleted_at"] if r else None,
            "present": r is not None,
            "role": roles.get(n),
        })
    return out


def _fuse_timeline(node_set: set, history: list[dict], edges: list[dict]) -> list[dict]:
    """Fuse per-node history + link creation into ONE chronological timeline.

    Event kinds: ``birth`` (approximate first trace), ``append`` (body grew as
    a prefix-preserving concatenation, with ``body_delta``), ``edit`` (body
    changed otherwise), ``status`` (lifecycle transition), ``description``,
    ``retype``, ``relocate``, ``tombstone``/``restore``, and ``link`` (edge
    created). Sorted by ``(changed_at, bucket, seq)`` so births lead, then
    history events in insertion order, then links -- deterministic even when
    several rows share the same second-resolution ``changed_at``.
    """
    keyed: list[tuple] = []  # (sortkey, event)

    # Approximate birth: earliest trace per node across history + edges.
    earliest: dict = {}
    for h in history:
        n, ts = h["name"], h["changed_at"]
        if ts and (n not in earliest or ts < earliest[n]):
            earliest[n] = ts
    for e in edges:
        ts = e["created_at"]
        for n in (e["src_name"], e["dst_name"]):
            if n in node_set and ts and (n not in earliest or ts < earliest[n]):
                earliest[n] = ts
    for n, ts in earliest.items():
        ev = {
            "ts": ts, "node": n, "kind": "birth", "approximate": True,
            "detail": "first trace (approximate birth -- created_at is NULL on pre-v50 rows)",
        }
        keyed.append(((ts, 0, 0), ev))

    # History-derived events. bucket=1, seq=history row id for stable ordering.
    for h in history:
        n, ts, seq = h["name"], h["changed_at"], h["id"]
        bb, ab = (h["before_body"] or ""), (h["after_body"] or "")
        if bb != ab:
            delta = len(ab) - len(bb)
            if ab.startswith(bb) and delta > 0:
                ev = {"ts": ts, "node": n, "kind": "append",
                      "body_delta": delta, "detail": f"append (+{delta} chars)"}
            else:
                sign = "+" if delta >= 0 else ""
                ev = {"ts": ts, "node": n, "kind": "edit",
                      "body_delta": delta,
                      "detail": f"edit body ({sign}{delta} chars)"}
            keyed.append(((ts, 1, seq), ev))
        if (h["before_status"] or None) != (h["after_status"] or None):
            frm = h["before_status"] or "(none)"
            to = h["after_status"] or "(none)"
            keyed.append(((ts, 1, seq), {
                "ts": ts, "node": n, "kind": "status",
                "from": h["before_status"], "to": h["after_status"],
                "detail": f"status {frm} -> {to}",
            }))
        if (h["before_description"] or None) != (h["after_description"] or None):
            keyed.append(((ts, 1, seq), {
                "ts": ts, "node": n, "kind": "description",
                "detail": "description changed",
            }))
        if (h["before_type"] or None) != (h["after_type"] or None):
            keyed.append(((ts, 1, seq), {
                "ts": ts, "node": n, "kind": "retype",
                "detail": f"type {h['before_type']} -> {h['after_type']}",
            }))
        if (h["before_workspace"] or None) != (h["after_workspace"] or None):
            keyed.append(((ts, 1, seq), {
                "ts": ts, "node": n, "kind": "relocate",
                "detail": (
                    f"workspace {h['before_workspace']} -> {h['after_workspace']}"
                ),
            }))
        if (h["before_deleted_at"] or None) != (h["after_deleted_at"] or None):
            if h["after_deleted_at"]:
                keyed.append(((ts, 1, seq), {
                    "ts": ts, "node": n, "kind": "tombstone",
                    "detail": "tombstoned (soft-delete)",
                }))
            else:
                keyed.append(((ts, 1, seq), {
                    "ts": ts, "node": n, "kind": "restore",
                    "detail": "restored from tombstone",
                }))

    # Link creation events. bucket=2 so a link created in the same second as a
    # body change reads after it.
    for e in edges:
        ts = e["created_at"]
        keyed.append(((ts, 2, 0), {
            "ts": ts, "node": e["src_name"], "kind": "link",
            "detail": f"{e['src_name']} -[{e['kind']}]-> {e['dst_name']}",
        }))

    # Sort chronologically. A missing ts sinks to the bottom deterministically.
    keyed.sort(key=lambda pair: (
        pair[0][0] or "9999-99-99", pair[0][1], pair[0][2] or 0,
    ))
    return [ev for _k, ev in keyed]


def _retired(row: dict | None) -> str | None:
    """``"deleted"`` for a tombstoned or vanished row, ``"archived"`` for a class=log one, else None."""
    if row is None or row.get("deleted_at"):
        return "deleted"
    return "archived" if row.get("class") == "log" else None


def memory_successors(workspace: str, name: str, *, db_path: Path | None = None) -> list[dict]:
    """The rows that supersede ``(workspace, name)``, each ``{name, workspace, retired}``; ``[]`` while it stands."""
    con = _ro_connect(db_path)
    try:
        rows = con.execute(
            "SELECT sl.src_name AS name, sl.workspace AS workspace, m.deleted_at, m.class "
            "FROM memory_links sl LEFT JOIN memory m "
            "  ON m.workspace = sl.workspace AND m.name = sl.src_name "
            "WHERE sl.kind = 'supersedes' AND sl.dst_name = ? "
            "AND COALESCE(sl.dst_workspace, sl.workspace) = ? ORDER BY sl.created_at, sl.src_name",
            (name, workspace),
        ).fetchall()
    finally:
        con.close()
    return [
        {"name": r["name"], "workspace": r["workspace"],
         "retired": _retired(dict(r) if r["class"] is not None else None)}
        for r in rows
    ]


_CHAIN_COLUMNS = "name, workspace, description, created_at, backing, kind, class, status, deleted_at"


def memory_supersedes_chain(workspace: str, slug: str, *, db_path: Path | None = None) -> dict:
    """The supersedes chain through ``slug``, oldest first, with its head and current value.

    Walks supersedes edges only, both ways and across owners, until the chain
    ends. Rows are ordered so a superseded row precedes its successor, ties by
    ``created_at`` (NULL, an unknown age, first). The head is the row nothing
    supersedes, the newest of several. Every change is a new row, so a retired
    head revives nothing it superseded: ``current`` names the head only while
    it is live, and ``newest_live`` names the row a restoring write supersedes.
    """
    start = (workspace, slug)
    nodes, edges, frontier = {start}, set(), [start]
    con = _ro_connect(db_path)
    try:
        while frontier:
            ws, name = frontier.pop()
            for r in [*_links_from(con, ws, [name]), *_links_into(con, ws, [name])]:
                if r["kind"] != "supersedes":
                    continue
                src = (r["src_workspace"], r["src_name"])
                dst = (r["dst_workspace"], r["dst_name"])
                edges.add((src, dst))
                for end in (src, dst):
                    if end not in nodes:
                        nodes.add(end)
                        frontier.append(end)
        found = {}
        for ws, name in nodes:
            row = con.execute(
                f"SELECT {_CHAIN_COLUMNS} FROM memory WHERE workspace = ? AND name = ?", (ws, name),
            ).fetchone()
            found[(ws, name)] = dict(row) if row else None
    finally:
        con.close()

    def age(key):
        created = (found[key] or {}).get("created_at")
        return (created is not None, created or "", key[1])

    waiting = {key: sum(1 for src, _ in edges if src == key) for key in nodes}
    ordered: list = []
    while waiting:
        ready = sorted((k for k, n in waiting.items() if n == 0), key=age) or sorted(waiting, key=age)
        key = ready[0]
        ordered.append(key)
        del waiting[key]
        for src, dst in edges:
            if dst == key and src in waiting:
                waiting[src] -= 1
    superseded = {dst for _, dst in edges}
    head = [k for k in ordered if k not in superseded][-1]
    items = []
    for key in ordered:
        row = found[key]
        items.append({
            "name": key[1], "workspace": key[0], "present": row is not None,
            **{c: (row or {}).get(c) for c in ("description", "created_at", "backing", "kind", "class", "status")},
            "retired": _retired(row), "head": key == head,
        })
    live = [i for i in items if i["retired"] != "deleted"]
    head_item = next(i for i in items if i["head"])
    return {
        "head": head_item["name"],
        "head_workspace": head_item["workspace"],
        "current": None if head_item["retired"] else head_item["name"],
        "newest_live": live[-1]["name"] if live else None,
        "items": items,
    }


def build_memory_story(
    workspace: str,
    slug: str,
    *,
    max_depth: int = _MEMORY_LINEAGE_MAX_DEPTH,
    db_path: Path | None = None,
) -> dict:
    """Assemble the full lineage story for ``slug`` as a plain-data dict.

    Resolves the lineage (BFS), batch-loads history and final states for the
    whole node set, and fuses everything into one chronological timeline.
    Pure read-only, batch (no N+1). Returns::

        {
            "seed": slug,
            "nodes": [{name, depth, role, workspace}, ...],
            "edges": [{src_name, dst_name, kind, created_at}, ...],
            "timeline": [event, ...],
            "final_states": [{name, class, status, type, ...}, ...],
        }

    History and final state are read in each node's own workspace, which
    differs from ``workspace`` past a link across owners.
    """
    lin = memory_lineage(workspace, slug, max_depth=max_depth, db_path=db_path)
    names = lin["nodes"]
    node_set = set(names)
    history: list[dict] = []
    finals_by_name: dict[str, dict] = {}
    for node_workspace in dict.fromkeys(lin["home"][n] for n in names):
        group = [n for n in names if lin["home"][n] == node_workspace]
        history += memory_history_for(node_workspace, group, db_path=db_path)
        for state in memory_final_states(node_workspace, group, lin["role"], db_path=db_path):
            finals_by_name[state["name"]] = state
    history.sort(key=lambda h: (h["changed_at"] or "", h["id"]))
    finals = [finals_by_name[n] for n in names]
    timeline = _fuse_timeline(node_set, history, lin["edges"])
    nodes = [
        {"name": n, "depth": lin["depth"].get(n), "role": lin["role"].get(n),
         "workspace": lin["home"][n]}
        for n in names
    ]
    return {
        "seed": slug,
        "nodes": nodes,
        "edges": lin["edges"],
        "timeline": timeline,
        "final_states": finals,
    }


__all__ = [
    "VALID_SURFACES",
    "VALID_GROUP_BY",
    "parse_when",
    "cross_surface_query",
    "DEFECT_ORIGINS",
    "NON_DEFECT_EVENT_SEVERITIES",
    "read_defects",
    "group_and_count",
    "aggregate_metrics",
    "sanitize_episodes_fts_query",
    "search_episodes_fts",
    "_highlight_snippet",
    "_extract_text_needle",
    "_row_text_for_snippet",
    # Curated-memory lineage / history read layer
    "get_memory_class_status",
    "memory_links_for",
    "memory_history_for",
    "memory_lineage",
    "memory_final_states",
    "memory_successors",
    "memory_supersedes_chain",
    "build_memory_story",
]
