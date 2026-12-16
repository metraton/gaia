"""One session's ledger, built from the database: PreCompact writes it, SessionStart renders it as ``## Resume point``."""

from __future__ import annotations

import json
import logging
import re
import shlex
import time
from pathlib import Path
from typing import Any, Optional

from gaia.paths.resolver import data_dir
from gaia.signals import change_phrase

logger = logging.getLogger(__name__)

RESUME_HEADER = "## Resume point"
CARD_OPENED_EVENT = "project.card_opened"
LIST_CAPS = {"projects": 5, "in_flight": 8, "pending": 6, "written": 5, "changed": 6, "branches": 5,
             "plan_tasks": 3, "proposals": 3}
SNAPSHOT_LISTED = frozenset({"projects", "written"})
TEXT_MAX_CHARS = 80
_PLAIN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_LEDGER_DIR = "session_ledger"
_LEDGER_MAX_AGE_SECONDS = 30 * 24 * 3600
_ISO = "%Y-%m-%dT%H:%M:%SZ"
_UNUSED_STATE = "approved/unused"
RECENT_WINDOW_SECONDS = 24 * 3600


def _ledger_path(session_id: str) -> Path:
    from gaia.session_snapshot import _resume_path

    return data_dir() / _LEDGER_DIR / f"{_resume_path(session_id).stem}.json"


def _in_flight(con, session_id: str, since: str) -> list[dict[str, Any]]:
    from gaia.session_snapshot import _open_contracts

    return [
        {"title": row["title"], "state": row["agent_state"], "contract_id": row["contract_id"] or row["agent_id"]}
        for row in _open_contracts(con, session_id)
    ]


def _pending(con, session_id: str, since: str) -> list[dict[str, Any]]:
    """Approvals still awaited, newest first: pending ones shown, named by an open turn or recently active; approved ones unused."""
    from gaia.approvals.reading import APPROVED, PENDING, UNUSED, live_sessions, read_on, sign_of_life
    from gaia.session_snapshot import _ago, _open_contracts

    rows = [dict(r) for r in con.execute(
        "SELECT a.id, a.payload_json, MAX(a.created_at, COALESCE(MAX(e.created_at), a.created_at)) AS last_activity, "
        "COALESCE(MAX(e.event_type = 'SHOWN'), 0) AS shown "
        "FROM approvals a LEFT JOIN approval_events e ON e.approval_id = a.id "
        "WHERE a.session_id = ? AND a.status IN ('pending', 'approved') "
        "GROUP BY a.id ORDER BY a.created_at DESC, a.id",
        (session_id,),
    )]
    readings = read_on(con, (r["id"] for r in rows), live=live_sessions())
    awaited = {row["approval_id"] for row in _open_contracts(con, session_id)
               if row["agent_state"] == "APPROVAL_REQUEST" and row["approval_id"]}
    alive_since = _ago(sign_of_life().total_seconds())
    pending = []
    for row in rows:
        reading = readings.get(row["id"], {})
        if reading.get("state") == PENDING:
            if not (row["shown"] or row["id"] in awaited or (row["last_activity"] or "") >= alive_since):
                continue
            state = PENDING
        elif reading.get("state") == APPROVED and reading.get("outcome") == UNUSED:
            state = _UNUSED_STATE
        else:
            continue
        try:
            what = json.loads(row["payload_json"] or "{}").get("what") or ""
        except (ValueError, AttributeError):
            what = ""
        pending.append({"id": row["id"], "what": str(what).strip(), "state": state})
    return pending


def _card(name: Any, workspace: Any) -> Optional[dict[str, Any]]:
    """One opened card as a plain project name and workspace, a ``workspace/name`` operand split; None when either is not a plain name."""
    name, workspace = str(name or ""), str(workspace or "")
    qualifier, slash, bare = name.partition("/")
    if slash and workspace in ("", qualifier):
        workspace, name = qualifier, bare
    if not _PLAIN_NAME.fullmatch(name) or (workspace and not _PLAIN_NAME.fullmatch(workspace)):
        return None
    return {"name": name, "workspace": workspace, "card": True, "turns": 0}


def _projects(con, session_id: str, since: str) -> list[dict[str, Any]]:
    """Projects whose card this session's orchestrator opened, named as its call named them and newest first, then those it only dispatched to, busiest first."""
    from gaia.store.project_context import name_variants, resolve_project

    cards: dict[tuple[str, str], dict[str, Any]] = {}
    for name, workspace in con.execute(
        "SELECT json_extract(payload, '$.name'), json_extract(payload, '$.workspace') FROM harness_events "
        "WHERE type = ? AND json_extract(payload, '$.session_id') = ? ORDER BY id DESC",
        (CARD_OPENED_EVENT, session_id),
    ).fetchall():
        card = _card(name, workspace)
        if card:
            cards.setdefault((card["name"].lower(), card["workspace"]), card)
    dispatched = []
    for display, turns in con.execute(
        "SELECT dispatch_project, COUNT(*) FROM agent_contract_handoffs WHERE session_id = ? "
        "AND dispatch_project IS NOT NULL GROUP BY dispatch_project ORDER BY COUNT(*) DESC, dispatch_project",
        (session_id,),
    ).fetchall():
        project = resolve_project(con, display)
        if project is None:
            continue
        folder = Path(display.partition(" (")[2].rstrip(")")).name
        spelled = {variant.lower() for known in (project["name"], folder) if known for variant in name_variants(known)}
        card = next((c for c in cards.values()
                     if c["name"].lower() in spelled and c["workspace"] in ("", project["workspace"])), None)
        if card is None:
            dispatched.append({"name": project["name"], "workspace": project["workspace"], "card": False, "turns": turns})
        else:
            card["turns"] += turns
            card["workspace"] = project["workspace"]
    return [*cards.values(), *dispatched]


def _written(con, session_id: str, since: str) -> list[dict[str, Any]]:
    """Every live memory row this session created (``origin_session_id``) or changed (a signal it wrote), newest first, whatever its age."""
    rows = con.execute(
        "SELECT m.workspace, m.name FROM memory m "
        "LEFT JOIN (SELECT workspace, ref, MAX(id) AS last_signal FROM signals "
        "  WHERE session_id = ? AND source = 'memory' AND op != 'delete' GROUP BY workspace, ref) s "
        "  ON s.workspace = m.workspace AND s.ref = m.name "
        "WHERE m.deleted_at IS NULL AND (m.origin_session_id = ? OR s.last_signal IS NOT NULL) "
        "ORDER BY m.updated_at DESC, m.name",
        (session_id, session_id),
    ).fetchall()
    return [{"workspace": r[0], "slug": r[1]} for r in rows]


def _changed(con, session_id: str, since: str) -> list[dict[str, Any]]:
    from gaia.signals import changed_since_birth

    return changed_since_birth(session_id)


def _sidecar(worktree: Path) -> Optional[dict[str, Any]]:
    """The identity a Gaia worktree records about itself, read from files alone so no git process runs."""
    from gaia.worktree import _LEGACY_METADATA_FILENAME, _METADATA_FILENAME

    candidates = [worktree / _LEGACY_METADATA_FILENAME]
    try:
        pointer = (worktree / ".git").read_text(encoding="utf-8").strip()
    except OSError:
        pointer = ""
    if pointer.startswith("gitdir:"):
        candidates.insert(0, Path(pointer.removeprefix("gitdir:").strip()) / _METADATA_FILENAME)
    for candidate in candidates:
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict):
            return raw
    return None


def _branches(con, session_id: str, since: str) -> list[dict[str, Any]]:
    """Worktrees under a declared workspace whose sidecar names a contract of an open chain of this session, or one born at or after *since*."""
    from gaia.session_snapshot import _open_contracts

    contracts = {r[0] for r in con.execute(
        "SELECT contract_id FROM agent_contract_handoffs WHERE session_id = ? AND contract_id IS NOT NULL "
        "AND created_at >= ?",
        (session_id, since),
    )}
    contracts.update(cid for row in _open_contracts(con, session_id) for cid in row["chain_contract_ids"] if cid)
    if not contracts:
        return []
    roots = [Path(r[0]) / ".project-worktrees" for r in con.execute(
        "SELECT root_path FROM workspaces WHERE root_path IS NOT NULL ORDER BY name"
    )]
    found = []
    for root in roots:
        for worktree in sorted(root.glob("*/*")):
            meta = _sidecar(worktree) if worktree.is_dir() else None
            if meta and meta.get("contract_id") in contracts:
                found.append({
                    "branch": meta.get("branch") or worktree.name,
                    "commit": str(meta.get("commit") or "")[:12],
                    "path": str(worktree),
                    "contract_id": meta["contract_id"],
                })
    return found


def _plan_tasks(con, session_id: str, since: str) -> list[dict[str, Any]]:
    """The plan tasks this session's turns executed, with their plan and brief, latest first.

    A brief or plan the orchestrator only edited is not attributable to a
    session: ``cli.invoked`` records the verb, never its operand.
    """
    rows = con.execute(
        "SELECT b.workspace, b.name, p.id, p.status, t.id, t.order_num, t.goal, t.status "
        "FROM agent_contract_handoffs h JOIN tasks t ON t.id = h.plan_task_id "
        "JOIN plans p ON p.id = t.plan_id JOIN briefs b ON b.id = p.brief_id "
        "WHERE h.session_id = ? GROUP BY t.id ORDER BY MAX(h.id) DESC",
        (session_id,),
    ).fetchall()
    return [{"workspace": r[0], "brief": r[1], "plan_id": r[2], "plan_status": r[3], "task_id": r[4],
             "order": r[5], "goal": r[6] or "", "task_status": r[7]} for r in rows]


def _proposal_title(payload: str) -> str:
    """The words a proposal is known by: the first description, title or slug its payload holds."""
    try:
        found = [json.loads(payload)]
    except (TypeError, ValueError):
        return str(payload or "")
    while found:
        item = found.pop(0)
        if isinstance(item, dict):
            for key in ("description", "title", "slug", "contract"):
                if isinstance(item.get(key), str) and item[key].strip():
                    return item[key]
            found.extend(item.values())
        elif isinstance(item, list):
            found.extend(item)
    return ""


def _proposals(con, session_id: str, since: str) -> list[dict[str, Any]]:
    """Proposals this session's turns made that still await the orchestrator's decision, newest first."""
    rows = con.execute(
        "SELECT pr.id, pr.kind, pr.payload, COALESCE(h.contract_id, h.agent_id) FROM proposals pr "
        "JOIN agent_contract_handoffs h ON h.id = pr.handoff_id "
        "WHERE h.session_id = ? AND pr.status = 'pending' ORDER BY pr.id DESC",
        (session_id,),
    ).fetchall()
    return [{"id": r[0], "kind": r[1], "title": _proposal_title(r[2]), "contract_id": r[3]} for r in rows]


_SOURCES = (("in_flight", _in_flight), ("pending", _pending), ("written", _written),
            ("changed", _changed), ("branches", _branches), ("projects", _projects),
            ("plan_tasks", _plan_tasks), ("proposals", _proposals))


def _since(previous_built_at: Optional[str]) -> str:
    """Where ``branches`` starts: the previous ledger, which already carried what came before, and never more than a day back."""
    floor = time.strftime(_ISO, time.gmtime(time.time() - RECENT_WINDOW_SECONDS))
    return max(previous_built_at or "", floor)


def build_ledger(session_id: str, compactions: int = 0, previous_built_at: Optional[str] = None) -> dict[str, Any]:
    """The ledger of *session_id* now; a source that fails contributes [] and is named in ``unavailable``."""
    ledger: dict[str, Any] = {
        "session_id": session_id,
        "compactions": compactions,
        "built_at": time.strftime(_ISO, time.gmtime()),
        "since": _since(previous_built_at),
        "unavailable": [],
        **{key: [] for key, _ in _SOURCES},
    }
    from gaia.store.reader import _connect

    con = _connect()
    try:
        for key, query in _SOURCES:
            try:
                ledger[key] = query(con, session_id, ledger["since"])
            except Exception:
                logger.warning("session ledger: %s unavailable", key, exc_info=True)
                ledger["unavailable"].append(key)
    finally:
        con.close()
    return ledger


def read_ledger(session_id: str) -> Optional[dict[str, Any]]:
    """The ledger PreCompact last wrote for *session_id*, or None when there is none or it cannot be read."""
    try:
        ledger = json.loads(_ledger_path(session_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return ledger if isinstance(ledger, dict) and ledger.get("session_id") == session_id else None


def write_ledger(session_id: str) -> Path:
    """Build *session_id*'s ledger with its compaction count raised by one, store it, and drop ledgers older than 30 days."""
    previous = read_ledger(session_id) or {}
    ledger = build_ledger(session_id, compactions=int(previous.get("compactions") or 0) + 1,
                          previous_built_at=previous.get("built_at"))
    path = _ledger_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix(".tmp")
    staging.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
    staging.replace(path)
    cutoff = time.time() - _LEDGER_MAX_AGE_SECONDS
    for stale in path.parent.glob("*.json"):
        try:
            if stale != path and stale.stat().st_mtime < cutoff:
                stale.unlink()
        except OSError:
            continue
    return path


def ledger_for_start(session_id: str, source: str) -> Optional[dict[str, Any]]:
    """The ledger a ``source`` start renders: the stored one after a compaction, else rebuilt now with the stored count."""
    if not session_id:
        return None
    stored = read_ledger(session_id)
    if source == "compact" and stored:
        return stored
    try:
        return build_ledger(session_id, compactions=int((stored or {}).get("compactions") or 0),
                            previous_built_at=(stored or {}).get("since"))
    except Exception:
        logger.warning("session ledger not rebuilt for %s", session_id, exc_info=True)
        return stored


def _clip(text: str) -> str:
    text = " ".join(text.split()).replace('"', "'")
    return text if len(text) <= TEXT_MAX_CHARS else text[: TEXT_MAX_CHARS - 3].rstrip() + "..."


def _project_line(project: dict[str, Any]) -> str:
    card = " card=opened" if project.get("card") else ""
    turns = f" turns={project['turns']}" if project.get("turns") else ""
    scope = f" --workspace {shlex.quote(project['workspace'])}" if project.get("workspace") else ""
    opener = f"gaia context project {shlex.quote(project['name'])}{scope}"
    return f"projects: {_clip(project['name'])}{card}{turns} open=`{opener}`"


_LINES = {
    "projects": _project_line,
    "in_flight": lambda c: f'in_flight: "{_clip(c["title"] or c["contract_id"])}" state={c["state"]} ref=contract:{c["contract_id"]}',
    "pending": lambda a: f'pending: {a["id"]} "{_clip(a["what"])}" state={a["state"]}',
    "written": lambda m: f'written: {m["slug"]} ref=memory:{m["workspace"]}/{m["slug"]}',
    "changed": lambda c: f'changed: {c["where"]} {change_phrase({**c, "title": _clip(c["title"])})}',
    "branches": lambda b: f'branches: {b["branch"]} at {b["commit"] or "unknown"}',
    "plan_tasks": lambda t: (f'plan_tasks: {t["workspace"]}/{t["brief"][:40]} task {t["order"]} id={t["task_id"]} '
                             f'"{_clip(t["goal"])}" status={t["task_status"]}'),
    "proposals": lambda p: (f'proposals: {p["id"]} {p["kind"]} "{_clip(p["title"])}" '
                            f'ref=contract:{p["contract_id"]}'),
}


def render_list(ledger: dict[str, Any], key: str) -> str:
    """Every item of the ledger's *key* list, one line each and uncapped; an empty or unavailable list says so."""
    if key in (ledger.get("unavailable") or []):
        return f"unavailable: {key}"
    return "\n".join(_LINES[key](item) for item in ledger.get(key) or []) or f"{key}: (none)"


def render_resume_point(ledger: dict[str, Any], note: Optional[str] = None, header: str = RESUME_HEADER) -> str:
    """*header* then the ledger as values with refs, each list capped with a ``(+N)`` remainder, which for a ``SNAPSHOT_LISTED`` list names the command that lists it whole, then the hand note whole."""
    lines = [header, f"session={ledger['session_id']} compactions={ledger.get('compactions') or 0}"]
    for key, line in _LINES.items():
        items = ledger.get(key) or []
        shown = [line(item) for item in items[: LIST_CAPS[key]]]
        rest = len(items) - len(shown)
        if rest and key in SNAPSHOT_LISTED:
            shown.append(f"{key}: (+{rest}) listed by `gaia session snapshot --session-id {ledger['session_id']} --list {key}`")
        elif rest:
            shown[-1] += f" (+{rest})"
        lines.extend(shown)
    if ledger.get("unavailable"):
        lines.append("unavailable: " + ",".join(ledger["unavailable"]))
    if note:
        lines.append(f'note: "{note.strip()}"')
    return "\n".join(lines)
