"""Memory and project-context proposals of closed turns, pending until the orchestrator decides."""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

DECISIONS = ("accepted", "dismissed")


def _hooks_importable() -> None:
    hooks_root = str(Path(__file__).resolve().parents[2] / "hooks")
    if hooks_root not in sys.path:
        sys.path.insert(0, hooks_root)


def _hook_parsers():
    _hooks_importable()
    from modules.agents.response_contract import parse_memory_delta
    from modules.context.context_writer import proposed_entries

    return parse_memory_delta, proposed_entries


_SLUG = re.compile(r"[a-z0-9][a-z0-9_.-]*")


def _answer_refusal(proposal: dict) -> Optional[str]:
    """Why a correction or confirmation of a stored row would tell the orchestrator nothing, or None."""
    operation = proposal.get("operation")
    change = proposal.get(operation) or {}
    if operation != "confirm" and not change.get("correction"):
        return None
    if not target_slug(proposal):
        return f"the {operation} names no row slug"
    body = str(change.get("body") or "").strip()
    if not body or (body.startswith("<") and body.endswith(">")):
        return f"its body is {body or 'empty'}: write what you found in your own words"
    return None


def _unwritable(proposal: dict) -> Optional[str]:
    if proposal.get("operation") != "create":
        return _answer_refusal(proposal)
    from gaia.store.memory_placement import MEMORY_KINDS, placement_refusal
    from gaia.store.writer import HOST_SCOPED_INITIATIVES, VALID_MEMORY_TYPES, _validate_curated_slug

    create = proposal.get("create") or {}
    slug, mem_type = str(create.get("slug") or ""), create.get("type")
    kind = create.get("kind")
    if mem_type not in VALID_MEMORY_TYPES:
        return f"type {mem_type!r} is not one of {list(VALID_MEMORY_TYPES)}"
    if not _SLUG.fullmatch(slug):
        return f"slug {slug!r} is not lowercase letters, digits and _ . -"
    if kind not in MEMORY_KINDS:
        return f"kind {kind!r} is required and is one of {', '.join(MEMORY_KINDS)}"
    try:
        _validate_curated_slug(slug, mem_type)
    except ValueError as exc:
        return str(exc)
    # Accepting writes a non-user proposal onto its contract's project, or onto gaia under a host initiative.
    if mem_type == "user":
        owner = "user"
    elif create.get("initiative") in HOST_SCOPED_INITIATIVES:
        owner = "gaia"
    else:
        owner = "project"
    return placement_refusal(owner, kind, create.get("until"))


def _refusal(item: dict, reason: str) -> str:
    return f"memory proposal {target_slug(item)!r} not recorded: {reason}"


def _split_memory(envelope: Any) -> tuple:
    """``(accepted, refused)``: the envelope's memory proposals `gaia memory add` takes, and ``[(proposal, reason)]`` for the rest."""
    if not isinstance(envelope, dict):
        return [], []
    parse_memory_delta, _entries = _hook_parsers()
    accepted, refused = [], []
    for item in parse_memory_delta("", parsed_contract=envelope).proposals:
        reason = _unwritable(item)
        if reason is None:
            accepted.append(item)
        else:
            refused.append((item, reason))
    return accepted, refused


_MEMORY_DELTA_SHAPE = (
    'shape: {"version": 1, "proposals": [{"operation": "create", "create": {...}}]} -- each proposal '
    'names its "operation" (create, append, reclassify, link, confirm) and carries an object under that '
    'same key; a correction to a stored row is {"operation": "append", "append": {"slug", "workspace", '
    '"correction": true, "body"}}, a confirmation that it holds {"operation": "confirm", "confirm": '
    '{"slug", "workspace", "body"}}'
)
_UPDATE_CONTRACTS_FIX = (
    'fix: each entry is {"contract": "<section>", "payload": {<keys to add or update>}} -- the keys are '
    'literally "contract" and "payload"; replace update_contracts with a corrected value '
    "(gaia contract set update_contracts '<json array>')"
)


def _memory_refusal(envelope: dict) -> list:
    """The refusal lines for a memory_delta the close would drop, whole or in part."""
    from gaia.store.writer import VALID_MEMORY_TYPES

    parse_memory_delta, _entries = _hook_parsers()
    malformed = parse_memory_delta(
        "", parsed_contract={"memory_delta": envelope.get("memory_delta")}).warnings
    _accepted, refused = _split_memory(envelope)
    if not (malformed or refused):
        return []
    lines = [f"memory_delta refused, {warning}: it would record nothing" for warning in malformed]
    lines += [f"memory_delta refused, {_refusal(item, reason)}" for item, reason in refused]
    if malformed:
        lines.append(_MEMORY_DELTA_SHAPE)
    if refused:
        lines.append(f"accepted types: {', '.join(VALID_MEMORY_TYPES)}")
    lines.append("fix: replace memory_delta with a corrected value (gaia contract set memory_delta '<json>')")
    return lines


def _context_refusal(clause: Any) -> list:
    """The refusal lines for an update_contracts clause the close would drop, whole or in part."""
    _hooks_importable()
    from modules.context.context_writer import _parse_clause

    _entries, _note, errors = _parse_clause(clause)
    if not errors:
        return []
    return [f"refused at write -- {error}" for error in errors] + [_UPDATE_CONTRACTS_FIX]


def refusal_message(envelope: Any) -> Optional[str]:
    """The write-time refusal for an envelope whose memory_delta or update_contracts the close would drop, or None."""
    if not isinstance(envelope, dict):
        return None
    lines = _memory_refusal(envelope) + _context_refusal(envelope.get("update_contracts"))
    return "\n".join(lines) or None


def extract_proposals(envelope: Any) -> list:
    """``[(kind, payload)]``: each memory proposal `gaia memory add` accepts, then each context entry; the rest go to stderr."""
    if not isinstance(envelope, dict):
        return []
    _parse, proposed_entries = _hook_parsers()
    memory, refused = _split_memory(envelope)
    for item, reason in refused:
        print(f"gaia: {_refusal(item, reason)}", file=sys.stderr)
    context, _note = proposed_entries(envelope.get("update_contracts"))
    return [("memory", item) for item in memory] + [("context", item) for item in context]


def _record_refusals(con: sqlite3.Connection, handoff_id: int, envelope: dict) -> None:
    """Add each refused memory proposal to the row's ``evidence_report.open_gaps``."""
    gaps = envelope.setdefault("evidence_report", {}).setdefault("open_gaps", [])
    new = [_refusal(item, reason) for item, reason in _split_memory(envelope)[1]]
    new = [text for text in new if text not in gaps]
    if new:
        gaps.extend(new)
        con.execute("UPDATE agent_contract_handoffs SET raw_handoff_json = ? WHERE id = ?",
                    (json.dumps(envelope), handoff_id))


def _row_project(con: sqlite3.Connection, handoff_id: int) -> Optional[str]:
    row = con.execute(
        "SELECT dispatch_project, workspace FROM agent_contract_handoffs WHERE id = ?",
        (handoff_id,),
    ).fetchone()
    if row is None or not row[0]:
        return None
    from gaia.store.project_context import resolve_project

    owner = resolve_project(con, row[0], row[1])
    return owner["identity"] if owner else row[0]


def _stored(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True)


def _insert(con: sqlite3.Connection, handoff_id: int, found: list) -> int:
    if not found:
        return 0
    project = _row_project(con, handoff_id)
    inserted = 0
    for index, (kind, payload) in enumerate(found):
        cur = con.execute(
            "INSERT OR IGNORE INTO proposals (handoff_id, item_index, kind, project, payload) "
            "VALUES (?, ?, ?, ?, ?)",
            (handoff_id, index, kind, project, _stored(payload)),
        )
        inserted += cur.rowcount
    return inserted


def record_proposals(con: sqlite3.Connection, handoff_id: int, envelope: Any) -> int:
    """Record ``envelope``'s proposals and recurring-gap threads for ``handoff_id``; a re-close replaces only what is still pending."""
    from gaia.store.recurring_gaps import thread_candidates

    con.execute("DELETE FROM proposals WHERE handoff_id = ? AND status = 'pending'", (handoff_id,))
    threads = [("thread", payload) for payload in thread_candidates(con, handoff_id, envelope)]
    return _insert(con, handoff_id, extract_proposals(envelope) + threads)


def record_close(con: sqlite3.Connection, handoff_id: int, raw_handoff_json: str) -> None:
    """Record a closing row's proposals in the caller's transaction, never failing the close."""
    try:
        envelope = json.loads(raw_handoff_json)
    except (TypeError, ValueError):
        return
    con.execute("SAVEPOINT record_proposals")
    try:
        record_proposals(con, handoff_id, envelope)
        if isinstance(envelope, dict):
            _record_refusals(con, handoff_id, envelope)
    except Exception as exc:
        con.execute("ROLLBACK TO SAVEPOINT record_proposals")
        print(f"gaia: proposals of handoff {handoff_id} not recorded: {exc}", file=sys.stderr)
    finally:
        con.execute("RELEASE SAVEPOINT record_proposals")
    con.execute("SAVEPOINT auto_apply")
    try:
        from gaia.context_drift import auto_apply

        auto_apply(con, handoff_id, envelope)
    except Exception as exc:
        con.execute("ROLLBACK TO SAVEPOINT auto_apply")
        print(f"gaia: context proposals of handoff {handoff_id} not auto-applied: {exc}", file=sys.stderr)
    finally:
        con.execute("RELEASE SAVEPOINT auto_apply")


def _decode(row: sqlite3.Row) -> dict:
    item = dict(row)
    item["payload"] = json.loads(item["payload"])
    return item


_SELECT = (
    "SELECT p.*, h.contract_id, h.agent_id FROM proposals p "
    "JOIN agent_contract_handoffs h ON h.id = p.handoff_id"
)


def list_proposals(
    *, status: Optional[str] = "pending", kind: Optional[str] = None,
    contract_id: Optional[str] = None, db_path: Optional[Path] = None,
) -> list:
    """Proposals oldest first, filtered by status (None for every status), kind and proposing contract."""
    from gaia.store.writer import _connect

    clauses, params = [], []
    for column, value in (("p.status", status), ("p.kind", kind), ("h.contract_id", contract_id)):
        if value is not None:
            clauses.append(f"{column} = ?")
            params.append(value)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    con = _connect(db_path)
    try:
        con.row_factory = sqlite3.Row
        return [_decode(row) for row in con.execute(f"{_SELECT}{where} ORDER BY p.id", params)]
    finally:
        con.close()


def get_proposal(proposal_id: int, *, db_path: Optional[Path] = None) -> Optional[dict]:
    """One proposal with its proposing contract, or None."""
    from gaia.store.writer import _connect

    con = _connect(db_path)
    try:
        con.row_factory = sqlite3.Row
        row = con.execute(f"{_SELECT} WHERE p.id = ?", (proposal_id,)).fetchone()
        return _decode(row) if row else None
    finally:
        con.close()


_LABEL_TEXT_MAX = 80


def target_slug(payload: dict) -> Optional[str]:
    """The memory row a memory proposal names, inside its operation object or in a sibling ``target``."""
    for holder in (payload.get(payload.get("operation")), payload.get("target")):
        if isinstance(holder, dict) and holder.get("slug"):
            return str(holder["slug"])
    return None


def label(item: dict) -> str:
    """A proposal in a few words: its operation and row, a thread's gap, or its context section."""
    payload = item["payload"]
    if item["kind"] == "context":
        return f"section {payload.get('contract')}"
    if item["kind"] == "thread":
        text = f"recurring gap: {payload.get('gap')}"
    else:
        operation = payload.get("operation")
        change = payload.get(operation) or {}
        if change.get("correction"):
            text = f"correction to {target_slug(payload) or '(no slug)'}: {change.get('body')}"
        elif operation == "confirm":
            text = f"{target_slug(payload) or '(no slug)'} holds, checked: {change.get('body')}"
        else:
            text = f"{operation} {target_slug(payload) or '(no slug)'}" + (
                f": {change['description']}" if change.get("description") else "")
    text = " ".join(text.split())
    return text if len(text) <= _LABEL_TEXT_MAX else f"{text[:_LABEL_TEXT_MAX].rstrip()}..."


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def decide_proposal(
    proposal_id: int, decision: str, *, decided_by: str, project: Optional[str] = None,
    note: Optional[str] = None, db_path: Optional[Path] = None,
) -> bool:
    """Mark a pending proposal accepted or dismissed; False when it is not pending."""
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {DECISIONS}, got {decision!r}")
    from gaia.store.writer import _connect

    con = _connect(db_path)
    try:
        cur = con.execute(
            "UPDATE proposals SET status = ?, project = COALESCE(?, project), decided_at = ?, "
            "decided_by = ?, decision_note = ? WHERE id = ? AND status = 'pending'",
            (decision, project, _now(), decided_by, note, proposal_id),
        )
        con.commit()
        return cur.rowcount == 1
    finally:
        con.close()


def _update_one(sql: str, params: tuple, db_path: Optional[Path]) -> bool:
    from gaia.store.writer import _connect

    con = _connect(db_path)
    try:
        cur = con.execute(sql, params)
        con.commit()
        return cur.rowcount == 1
    finally:
        con.close()


def note_decision(proposal_id: int, note: str, *, db_path: Optional[Path] = None) -> bool:
    """Record what a decided proposal's acceptance wrote; False when it is still pending."""
    return _update_one("UPDATE proposals SET decision_note = ? WHERE id = ? AND status != 'pending'",
                       (note, proposal_id), db_path)


def reopen_proposal(
    proposal_id: int, *, project: Optional[str], db_path: Optional[Path] = None,
) -> bool:
    """Return an accepted proposal whose write failed to pending, restoring its ``project``."""
    return _update_one(
        "UPDATE proposals SET status = 'pending', project = ?, decided_at = NULL, "
        "decided_by = NULL, decision_note = NULL WHERE id = ? AND status = 'accepted'",
        (project, proposal_id), db_path)


_PENDING_CONTEXT = "WHERE p.status = 'pending' AND p.kind = 'context'"
_APPLIED_BY_ITS_CONTRACT = (
    "SELECT p.id, h.contract_id, h.workspace, p.project, p.payload, x.project_identity, x.changed_at "
    "FROM proposals p JOIN agent_contract_handoffs h ON h.id = p.handoff_id "
    "JOIN project_context_history x ON x.proposed_by = h.contract_id "
    "AND x.contract_name = json_extract(p.payload, '$.contract') "
    f"{_PENDING_CONTEXT} ORDER BY p.id, x.id"
)


def accept_landed(
    contract_id: str, entries: list, *, decided_by: str, note: str,
    db_path: Optional[Path] = None,
) -> list:
    """Mark accepted the pending context proposals of ``contract_id`` that hold one of ``entries``; return their ids."""
    from gaia.store.writer import _connect

    if not entries:
        return []
    con = _connect(db_path)
    try:
        marks = ", ".join("?" for _ in entries)
        pending = [row[0] for row in con.execute(
            "SELECT p.id FROM proposals p JOIN agent_contract_handoffs h ON h.id = p.handoff_id "
            f"{_PENDING_CONTEXT} AND h.contract_id = ? AND p.payload IN ({marks}) ORDER BY p.id",
            (contract_id, *map(_stored, entries)))]
    finally:
        con.close()
    return [proposal_id for proposal_id in pending
            if decide_proposal(proposal_id, "accepted", decided_by=decided_by, note=note,
                               db_path=db_path)]


def _deciding_project(con: sqlite3.Connection, entry: dict, project: Optional[str],
                      workspace: Optional[str]) -> Optional[str]:
    """The one project ``context_writer._route`` writes ``entry`` under, or None when its keys or nothing name it."""
    from gaia.store.project_context import resolve_project

    if entry.get("project"):
        owner = resolve_project(con, entry["project"], workspace)
        return owner["identity"] if owner else str(entry["project"])
    return None if entry.get("contract") == "project_identity" else project


def reconcile_applied(*, apply: bool = False, db_path: Optional[Path] = None) -> dict:
    """List, or with ``apply`` accept, each pending context proposal whose contract already wrote its section."""
    from gaia.store.writer import _connect

    con = _connect(db_path)
    try:
        written: dict = {}
        rows = con.execute(_APPLIED_BY_ITS_CONTRACT).fetchall()
        for proposal_id, contract_id, workspace, project, payload, wrote_to, wrote_at in rows:
            entry = json.loads(payload)
            if _deciding_project(con, entry, project, workspace) in (None, wrote_to):
                written.setdefault(proposal_id, {
                    "id": proposal_id, "contract_id": contract_id, "contract": entry["contract"],
                    "project": wrote_to, "written_at": wrote_at})
    finally:
        con.close()
    found = list(written.values())
    if apply:
        found = [item for item in found if decide_proposal(
            item["id"], "accepted", decided_by="reconcile", project=item["project"],
            note=f"its contract wrote {item['contract']} at {item['written_at']}", db_path=db_path)]
    return {"applied": apply, "proposals": found}


def backfill_proposals(
    *, since_days: int = 30, apply: bool = False, db_path: Optional[Path] = None,
) -> dict:
    """Count, or with ``apply`` insert, the proposals of rows closed in the last ``since_days``."""
    from gaia.store.writer import _connect

    cutoff = (datetime.now(timezone.utc) - timedelta(days=since_days)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    report = {"since": cutoff, "rows_scanned": 0, "rows_with_proposals": 0,
              "proposals": 0, "inserted": 0, "applied": apply}
    con = _connect(db_path)
    try:
        rows = con.execute(
            "SELECT id, raw_handoff_json FROM agent_contract_handoffs "
            "WHERE created_at >= ? AND agent_state != 'DISPATCHED' ORDER BY id", (cutoff,),
        ).fetchall()
        for handoff_id, raw in rows:
            report["rows_scanned"] += 1
            try:
                found = extract_proposals(json.loads(raw or "null"))
            except ValueError:
                continue
            if not found:
                continue
            report["rows_with_proposals"] += 1
            report["proposals"] += len(found)
            if apply:
                report["inserted"] += _insert(con, handoff_id, found)
        if apply:
            con.commit()
        return report
    finally:
        con.close()
