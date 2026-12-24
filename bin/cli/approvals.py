"""
gaia approvals -- request, present, decide and inspect T3 approvals.

Subcommands: list, pending, show, question, revoke, approve, audit-secrets,
request-set, request-file-write, history, replay, reject (``--all`` rejects
every pending one), reject-all, clean and stats, plus the host lanes
registered in ``register``. ``gaia approvals <subcommand> --help`` carries the
arguments of each.

All subcommands exit 0 on success, 1 on error.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sys
import time
from pathlib import Path

# hooks/ and the plugin root go on sys.path so `modules.security.approval_grants` imports.
_SCRIPT_DIR = Path(__file__).resolve().parent
_BIN_DIR = _SCRIPT_DIR.parent
_PLUGIN_ROOT = _BIN_DIR.parent
_HOOKS_DIR = _PLUGIN_ROOT / "hooks"

for _p in [str(_HOOKS_DIR), str(_PLUGIN_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _import_grants_dir():
    """Get the grants directory path for approval files.

    Resolution order mirrors get_plugin_data_dir() in paths.py:
    1. CLAUDE_PLUGIN_DATA env var (set by Claude Code at runtime) -- data
       lives at <CLAUDE_PLUGIN_DATA>/cache/approvals/.
    2. Delegate to the approval_grants module which calls get_plugin_data_dir(),
       which in turn walks up from CWD to find .claude/.

    Keeping CLAUDE_PLUGIN_DATA as the first check ensures the CLI finds the
    same approvals directory the hooks use when invoked from any working
    directory (e.g. from inside gaia-dev/ during development).
    """
    import os
    plugin_data = os.environ.get("CLAUDE_PLUGIN_DATA")
    if plugin_data:
        return Path(plugin_data) / "cache" / "approvals"
    from modules.security.approval_grants import _get_grants_dir
    return _get_grants_dir()


def _import_writer():
    """Import gaia.store.writer lazily to allow mocking in tests."""
    from gaia.store import writer
    return writer


def _format_age(seconds: float) -> str:
    """Format seconds into a human-readable age string."""
    if seconds < 60:
        return f"{int(seconds)}s"
    if seconds < 3600:
        return f"{int(seconds / 60)}m"
    if seconds < 86400:
        return f"{int(seconds / 3600)}h"
    return f"{int(seconds / 86400)}d"


def _nonce_short(nonce: str) -> str:
    """Return the 8-char short form used in P-XXXX display."""
    return nonce[:8] if nonce else "?"


def _approval_id_label(nonce: str) -> str:
    """Return the P-XXXX label for display."""
    return f"P-{_nonce_short(nonce)}"


def _is_canonical_approval_id(value: object) -> bool:
    """Return whether value is the complete opaque approval machine id."""
    return (
        isinstance(value, str)
        and len(value) == 34
        and value.startswith("P-")
        and all(char in "0123456789abcdef" for char in value[2:])
    )


def _require_canonical_approval_id(value: object, args=None) -> str | None:
    """Return a trimmed canonical id or print the explicit identity error."""
    approval_id = value.strip() if isinstance(value, str) else ""
    if _is_canonical_approval_id(approval_id):
        return approval_id
    _print_error(
        "Approval lookup requires the canonical approval_id P-<32 lowercase hex>; "
        "short display labels and raw nonces are not lookup keys.",
        args,
    )
    return None


def _pending_to_display(p: dict) -> dict:
    """Convert a raw pending dict to a display-friendly dict."""
    nonce = p.get("nonce", "")
    ts = float(p.get("timestamp", 0))
    age_secs = time.time() - ts if ts else 0
    ctx = p.get("context") or {}
    return {
        "approval_id": _approval_id_label(nonce),
        "nonce_prefix": _nonce_short(nonce),
        "state": p.get("state"),
        "command": p.get("command", ""),
        "verb": p.get("danger_verb", ""),
        "category": p.get("danger_category", ""),
        "age": _format_age(age_secs),
        "age_seconds": round(age_secs),
        "session_id": p.get("session_id", ""),
        "source": ctx.get("source", ""),
        "description": ctx.get("description", ""),
        "risk": ctx.get("risk", ""),
        "rollback": ctx.get("rollback", ""),
        "branch": ctx.get("branch", ""),
        "files_changed": ctx.get("files_changed", []),
        "scope_type": p.get("scope_type", ""),
        "timestamp": ts,
    }


def _pending_to_machine(p: dict) -> dict:
    """Return the complete pending representation used by JSON consumers."""
    payload = p.get("_sealed_payload")
    if not isinstance(payload, dict):
        payload = {}

    from adapters.consent_presentation import payload_commands

    approval_id = p.get("approval_id", "")
    if not approval_id:
        nonce = p.get("nonce", "")
        approval_id = f"P-{nonce}" if nonce else ""

    binding = payload.get("binding")
    if not isinstance(binding, dict):
        binding = {
            key: value
            for key, value in (
                ("agent_id", p.get("agent_id")),
                ("session_id", p.get("session_id")),
                ("call_id", payload.get("call_id")),
            )
            if value
        }

    return {
        "approval_id": approval_id,
        "display_label": _approval_id_label(
            approval_id[2:] if approval_id.startswith("P-") else approval_id
        ),
        "status": p.get("status"),
        "state": p.get("state"),
        "operation": payload.get("operation"),
        "exact_content": payload.get("exact_content"),
        "commands": list(payload_commands(payload)),
        "command_set": payload.get("command_set"),
        "scope": payload.get("scope"),
        "impact": payload.get("impact"),
        "risk_level": payload.get("risk_level"),
        "rollback": payload.get("rollback_hint", payload.get("rollback")),
        "verification": payload.get("verification"),
        "rationale": payload.get("rationale"),
        "request_fingerprint": payload.get("request_fingerprint"),
        "payload_fingerprint": p.get("fingerprint"),
        "correlation_id": payload.get("correlation_id"),
        "binding": binding,
        "agent_id": p.get("agent_id"),
        "session_id": p.get("session_id"),
        "created_at": p.get("created_at"),
        "decided_at": p.get("decided_at"),
        "age_seconds": p.get("age_seconds"),
        "stale": p.get("stale"),
        "sealed_payload": payload,
    }


def _scan_pending_shared(exclude_live_sessions: bool = False) -> list:
    """Return the pending approvals across all sessions.

    Queries gaia.approvals.store (all_sessions=True); every pending type (T3
    commands, COMMAND_SET batches, SCOPE_FILE_PATH file-write blocks) lives in
    the DB.

    When ``exclude_live_sessions=True``, only pendings whose owning session
    the registry does not hold live are returned (session_registry.
    get_live_sessions(), when available). ``--orphans-only`` does not use it:
    it filters on the reading's ``orphaned`` state, which also weighs recent
    activity and the pending TTL.

    Returns a list of dicts in the shape _pending_to_display() expects.

    Raises:
        Exception: propagated from the store; cmd_list swallows it and lists
            no pending, the reject paths report it and exit 1.
    """
    store = _import_approval_store()
    rows = store.list_pending(all_sessions=True)

    # Optional liveness filter.
    if exclude_live_sessions:
        try:
            import sys as _sys
            import pathlib as _pl
            # Ensure hooks/ is importable (mirrors the top-of-file sys.path setup).
            _hooks_dir = str(_PLUGIN_ROOT / "hooks")
            if _hooks_dir not in _sys.path:
                _sys.path.insert(0, _hooks_dir)
            from modules.session.session_registry import get_live_sessions
            live = get_live_sessions(include_headless=False)
            rows = [r for r in rows if r.get("session_id") not in live]
        except Exception:
            pass  # Conservative: return all on registry failure

    results = []
    for row in rows:
        payload_json = row.get("payload_json") or "{}"
        try:
            payload = json.loads(payload_json)
        except (json.JSONDecodeError, TypeError):
            payload = {}

        # Extract command: prefer exact_content, fall back to first command.
        command = (
            payload.get("exact_content")
            or (payload.get("commands") or [None])[0]
            or payload.get("operation")
            or ""
        )

        # Extract verb and category from operation field.
        operation = payload.get("operation", "")
        danger_verb = "unknown"
        danger_category = "MUTATIVE"
        if ": " in operation:
            danger_verb = operation.rsplit(": ", 1)[-1].strip()
        if " command intercepted" in operation:
            danger_category = operation.split(" command intercepted")[0].strip()

        # Compute timestamp from created_at.
        created_at_str = row.get("created_at", "")
        ts: float = 0.0
        if created_at_str:
            try:
                from datetime import datetime as _dt, timezone as _tz
                dt = _dt.strptime(created_at_str, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=_tz.utc
                )
                ts = dt.timestamp()
            except (ValueError, TypeError):
                ts = 0.0

        approval_id = row.get("id", "")
        # nonce: strip the "P-" prefix so _pending_to_display's
        # _approval_id_label("P-" + nonce_prefix) works correctly.
        nonce = approval_id[2:] if approval_id.startswith("P-") else approval_id

        results.append({
            "approval_id": approval_id,
            "nonce": nonce,
            "status": row.get("status"),
            "fingerprint": row.get("fingerprint"),
            "agent_id": row.get("agent_id"),
            "session_id": row.get("session_id", ""),
            "created_at": row.get("created_at"),
            "decided_at": row.get("decided_at"),
            "age_seconds": row.get("age_seconds"),
            "stale": row.get("stale"),
            "_sealed_payload": payload,
            "command": command,
            "danger_verb": danger_verb,
            "danger_category": danger_category,
            "scope_type": payload.get("scope", "semantic_signature"),
            "timestamp": ts,
            "context": {
                "description": payload.get("rationale", ""),
                "risk": payload.get("risk_level", "medium"),
                "rollback": payload.get("rollback_hint"),
                "source": "db",
            },
        })

    results.sort(key=lambda d: d.get("timestamp", 0), reverse=True)
    return results


# Grant rows are written only by insert_semantic_grant() and insert_plan_command_set()
# (gaia/store/writer.py), after a decision is recorded, so a grant with no approvals-table
# row (pre-v12 or orphaned) still implies approved.
_GRANT_DECISION_FALLBACK = "approved"


def _resolve_decision_status(approval_id: str) -> str:
    """Look up the one authoritative consent decision for a single grant.

    Used by call sites that render exactly one approval_grants row (cmd_show)
    where a bulk lookup would be overkill. cmd_list resolves the same field
    for every row in one query via gaia.approvals.store.get_status_map()
    instead of calling this per row.
    """
    try:
        store = _import_approval_store()
        row = store.get_by_id(approval_id)
    except Exception:
        return _GRANT_DECISION_FALLBACK
    if row is None:
        return _GRANT_DECISION_FALLBACK
    return row.get("status") or _GRANT_DECISION_FALLBACK


def _grant_to_display(g: dict, decision_status: str | None = None) -> dict:
    """Convert a DB approval_grants row to a display-friendly dict.

    ``status`` in the returned dict is the consent decision -- pending,
    approved, rejected, revoked, expired -- read from the approvals table
    (the same table cmd_revoke/cmd_approve/cmd_reject consult), never the raw
    approval_grants.status column. That column is a different, orthogonal
    fact -- whether this already-approved grant's commands are still
    consumable -- and is returned separately as ``grant_state``. An approved
    grant sitting on unconsumed commands has grant_state='PENDING', which is
    not a pending DECISION.

    Args:
        g: The raw approval_grants row.
        decision_status: The approvals.status value for this approval_id,
            pre-resolved by the caller (cmd_list batches this for every row in
            one query). When omitted, resolved here with a single lookup --
            the right choice only for a single-row call site.
    """
    approval_id = g.get("approval_id", "")
    created_at = g.get("created_at", "")
    # Compute age from ISO8601 created_at
    age_secs = 0.0
    try:
        from datetime import datetime, timezone
        created = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        age_secs = (datetime.now(timezone.utc) - created).total_seconds()
    except Exception:
        pass

    command_set = []
    try:
        command_set = json.loads(g.get("command_set_json") or "[]")
    except Exception:
        pass

    # Normalize command_set shape. SCOPE_SEMANTIC_SIGNATURE grants (the dominant
    # case) store a single command as a dict; COMMAND_SET grants store a list of
    # command dicts. A dict indexed as command_set[0] raises KeyError: 0.
    if isinstance(command_set, dict):
        first_cmd = command_set.get("command", "")
        command_count = 1
    elif isinstance(command_set, list):
        first_cmd = command_set[0].get("command", "") if command_set else ""
        command_count = len(command_set)
    else:
        first_cmd = ""
        command_count = 0

    if decision_status is None:
        decision_status = _resolve_decision_status(approval_id)

    return {
        "approval_id": approval_id,
        "status": decision_status,
        "grant_state": g.get("status", ""),
        "scope": g.get("scope", ""),
        "session_id": g.get("session_id", ""),
        "agent_id": g.get("agent_id", ""),
        "created_at": created_at,
        "expires_at": g.get("expires_at", ""),
        "age": _format_age(age_secs),
        "age_seconds": round(age_secs),
        "command_count": command_count,
        "first_command": first_cmd,
        "command_set": command_set,
        "completed_indexes": json.loads(g.get("consumed_indexes_json") or "[]"),
        "next_index": g.get("next_index", 0),
        "failed_index": g.get("failed_index"),
        "failure_reason": g.get("failure_reason"),
        "request_fingerprint": g.get("request_fingerprint"),
        "source": g.get("source", "legacy"),
    }


def cmd_list(args) -> int:
    """List approval grants and pending approvals from the DB.

    ``--orphans-only`` keeps the pending approvals whose reading is
    ``orphaned`` -- the one rule every reader applies -- so a request past its
    TTL reads expired here too, never orphaned. An orphan belongs to a session
    that is gone, so it is looked for in every session.

    Each DB-grants row carries two independent statuses -- ``status``, the
    consent decision resolved from the approvals table (batched below via
    ``get_status_map`` so this never drifts from what cmd_revoke/cmd_approve/
    cmd_reject act on), and ``grant_state``, the row's own consumption
    lifecycle (PENDING/CONSUMED/FAILED/REVOKED/EXPIRED). Never collapse the
    two: a grant can be an approved decision (``status``) with unconsumed
    commands still live (``grant_state='PENDING'``), which is not a pending
    decision.
    """
    from gaia.approvals.reading import scope_trailer, session_scope

    orphans_only = getattr(args, "orphans_only", False)
    all_sessions = getattr(args, "all_sessions", False) or orphans_only
    session_id = _scope_session(args)

    # DB-backed grant listing (primary path for COMMAND_SET grants)
    try:
        writer = _import_writer()
        db_grants = writer.list_approval_grants(
            session_id=None if all_sessions else session_id or None,
            limit=200,
        )
    except Exception:
        db_grants = []

    pending_rows = []
    try:
        pending_rows = _scan_pending_shared()
    except Exception:
        pass

    # One query resolves every row's consent decision from the approvals table
    # (see _grant_to_display for why it is not approval_grants.status).
    decision_statuses: dict = {}
    if db_grants:
        try:
            store = _import_approval_store()
            decision_statuses = store.get_status_map(
                [g.get("approval_id", "") for g in db_grants]
            )
        except Exception:
            decision_statuses = {}

    readings = _read(
        [p.get("approval_id") for p in pending_rows] + [g.get("approval_id") for g in db_grants]
    )
    db_items = []
    for g in db_grants:
        item = _grant_to_display(
            g, decision_statuses.get(g.get("approval_id", ""), _GRANT_DECISION_FALLBACK)
        )
        item["outcome"] = readings.get(item["approval_id"], {}).get("outcome")
        db_items.append(item)
    for p in pending_rows:
        p["state"] = readings.get(p.get("approval_id"), {}).get("state")
    pending_rows, tally = session_scope(
        pending_rows, session_id, all_sessions=all_sessions,
        include_stale=getattr(args, "include_stale", False) or orphans_only,
    )
    if orphans_only:
        from gaia.approvals.reading import ORPHANED

        pending_rows = [p for p in pending_rows if p["state"] == ORPHANED]
    pending_display_items = [_pending_to_display(p) for p in pending_rows]

    if getattr(args, "json", False):
        pending_items = [_pending_to_machine(p) for p in pending_rows]
        print(json.dumps({
            "grants": db_items,
            "pending": pending_items,
            # Backward-compatible alias of `pending`; new consumers must use `pending`.
            "pending_fs": pending_items,
            "count": len(db_items) + len(pending_items),
            "scope": tally,
        }, indent=2))
        return 0

    if not db_items and not pending_display_items:
        print("No active grants or pending approvals.")
        print(scope_trailer(tally))
        return 0

    if db_items:
        # STATUS is the consent decision; GRANT_STATE is the consumption lifecycle
        # (PENDING=still consumable, CONSUMED, FAILED, REVOKED, EXPIRED).
        print(
            f"\n{'APPROVAL_ID':<34}  {'STATUS':<10}  {'GRANT_STATE':<12}  {'OUTCOME':<15}  "
            f"{'AGE':<6}  {'CMD_COUNT':<10}  FIRST_COMMAND"
        )
        print("-" * 109)
        for item in db_items:
            cmd_preview = item["first_command"][:30]
            print(
                f"{item['approval_id']:<34}  "
                f"{item['status'].upper():<10}  "
                f"{item['grant_state']:<12}  "
                f"{item['outcome'] or '-':<15}  "
                f"{item['age']:<6}  "
                f"{str(item['command_count']):<10}  "
                f"{cmd_preview}"
            )
        print(f"\n{len(db_items)} DB grant(s).")

    if pending_display_items:
        print(f"\n{'ID':<12}  {'STATE':<9}  {'AGE':<6}  {'VERB':<10}  {'SOURCE':<16}  COMMAND")
        print("-" * 81)
        for item in pending_display_items:
            cmd_preview = item["command"][:40]
            source = item["source"][:14] if item["source"] else "-"
            print(
                f"{item['approval_id']:<12}  "
                f"{item['state'] or '-':<9}  "
                f"{item['age']:<6}  "
                f"{item['verb']:<10}  "
                f"{source:<16}  "
                f"{cmd_preview}"
            )
        print(f"\n{len(pending_display_items)} pending approval(s).")

    print(scope_trailer(tally))
    return 0


def cmd_show(args) -> int:
    """Show full details of a specific approval grant or pending approval.

    Grant compatibility accepts an exact stored grant id. Pending approvals
    require the canonical ``P-<32 lowercase hex>`` id and resolve by exact
    equality in the approvals store. Display labels and raw nonces are never
    lookup keys.
    """
    raw_id = _require_canonical_approval_id(args.approval_id, args)
    if raw_id is None:
        return 1

    # 1. Try DB lookup by full approval_id
    db_row = None
    try:
        writer = _import_writer()
        rows = writer.list_approval_grants(limit=1000)
        for row in rows:
            if row.get("approval_id") == raw_id:
                db_row = row
                break
    except Exception:
        pass

    if db_row is not None:
        item = _grant_to_display(db_row)
        if getattr(args, "json", False):
            detail = dict(db_row)
            # db_row's own "status" is the grant-consumption field (see _grant_to_display);
            # the consent decision rides alongside it under its own name.
            detail["decision_status"] = item["status"]
            detail["grant_state"] = item["grant_state"]
            print(json.dumps(detail, indent=2))
            return 0
        lines = [
            f"Grant {item['approval_id']}",
            "",
            f"  Status      : {item['status'].upper()}",
            f"  Grant state : {item['grant_state']}",
            f"  Scope       : {item['scope']}",
            f"  Age         : {item['age']}",
            f"  Session     : {item['session_id']}",
            f"  Agent       : {item['agent_id']}",
            f"  Created     : {item['created_at']}",
            f"  Expires     : {item['expires_at']}",
            f"  Commands    : {item['command_count']}",
        ]
        for i, cmd_item in enumerate(item["command_set"]):
            lines.append(f"  [{i}] {cmd_item.get('command', '')}")
            if cmd_item.get("rationale"):
                lines.append(f"      rationale: {cmd_item['rationale']}")
        lines.append("")
        lines.append(f"  To revoke : gaia approvals revoke {item['approval_id']}")
        print("\n".join(lines))
        return 0

    # 2. Pending approvals are DB-only and resolve by exact canonical id.
    try:
        store = _import_approval_store()
        raw = store.get_by_id(raw_id)
    except Exception as exc:
        _print_error(f"Failed to load approval: {exc}", args)
        return 1

    if raw is None:
        _print_error(f"No approval found for ID: {raw_id}", args)
        return 1

    events = store.get_history(raw_id)

    if getattr(args, "json", False):
        print(json.dumps({"approval": raw, "events": events}, indent=2, default=str))
        return 0

    display = _import_approval_display()
    display.print_approval_detail(raw, events)
    return 0


def _record_grant_revoked(args, approval_id: str, verb: str) -> None:
    """Append REVOKED to the approval's chain under the resolved identity; the decision row stays as signed.

    A grant older than the ``approvals`` table has no chain to append to.
    """
    store = _import_approval_store()
    if store.get_by_id(approval_id) is None:
        return
    session_id, agent_id = _withdrawer(args)
    reason = getattr(args, "reason", None) or "grant revoked"
    store.record_event(
        approval_id, "REVOKED", agent_id=agent_id, session_id=session_id,
        metadata_json=json.dumps(
            {"reason": reason, "source": f"gaia approvals {verb}"}, sort_keys=True,
        ),
    )


def _revoke_grant(args, approval_id: str | None = None, *, verb: str = "revoke") -> int:
    """Revoke an active command_set grant by its approval_id (legacy path).

    Calls ``writer.revoke_approval_grant(approval_id)`` to mark the grant
    REVOKED in the DB, then records who revoked it in the approval's event
    chain.  After revocation, any unconsumed commands in the command_set will
    require fresh approval.

    This is the legacy ``approval_grants``-table path. It is invoked as the
    fallback by the unified :func:`cmd_revoke` when an id is not found in the
    new ``approvals`` table.

    ``approval_id`` overrides the one carried by ``args`` for callers that
    already hold the exact stored id; ``verb`` names the command in the event.

    Exits 0 on success, 1 if the grant is not found or already in a terminal
    state.
    """
    approval_id = (approval_id or args.approval_id).strip()

    try:
        from gaia.approvals import core
        core.require_own_turn(approval_id)
        result = _import_writer().revoke_approval_grant(approval_id)
    except Exception as exc:
        _print_error(f"Failed to revoke grant: {exc}", args)
        return 1

    status = result.get("status")
    if status == "applied":
        try:
            _record_grant_revoked(args, approval_id, verb)
        except Exception as exc:
            _print_error(f"Grant {approval_id} revoked, but its audit event was not written: {exc}", args)
            return 1
        print(f"Revoked approval_id={approval_id}")
        return 0
    elif status == "not_found":
        _print_error(f"No active grant found for approval_id={approval_id}", args)
        return 1
    elif status == "no_op":
        current = result.get("current_status", "unknown")
        _print_error(
            f"Grant {approval_id} is already in terminal state: {current}",
            args,
        )
        return 1
    else:
        reason = result.get("reason", "unknown error")
        _print_error(f"Revoke failed: {reason}", args)
        return 1


def _reject_live_grant(args, approval_id: str) -> int:
    """Close the exact still-live grant when no pending decision row matches.

    ``list_pending`` cannot see an approval whose decision was already taken,
    so an approved set not yet consumed is looked up among the live grants.
    Reject means "do not let this run"; on a live grant that is the same close
    :func:`cmd_revoke` performs, and it leaves the recorded decision untouched.

    Exits 0 when that exact grant was closed, otherwise 1.
    """
    try:
        writer = _import_writer()
        live = [
            row for row in writer.list_approval_grants(status="PENDING", limit=500)
            if row.get("approval_id") == approval_id
        ]
    except Exception as exc:
        _print_error(f"Failed to look up grants: {exc}", args)
        return 1

    if len(live) != 1:
        return _report_already_withdrawn(args, approval_id)

    return _revoke_grant(args, live[0]["approval_id"], verb="reject")


#: Terminal states in which an approval can no longer run: reject has nothing left to do.
_WITHDRAWN_STATES = frozenset({"rejected", "revoked", "expired"})


def _report_already_withdrawn(args, approval_id: str) -> int:
    """Succeed on an approval already withdrawn -- say how and by what -- and fail on anything else.

    An automatic pending is withdrawn the moment its requester's own
    request replaces it, so a later reject finds it closed; the intent,
    that it never runs, already holds. An approval that ran, or an unknown id,
    still fails.
    """
    row = _import_approval_store().get_by_id(approval_id)
    status = (row or {}).get("status")
    if status not in _WITHDRAWN_STATES:
        _print_error(
            f"Cannot reject {approval_id}: it is {status or 'unknown'}, "
            "with no pending request and no live grant to withdraw",
            args,
        )
        return 1
    replaced = _replacement_of(approval_id)
    detail = f"replaced by {replaced}" if replaced else status
    if getattr(args, "json", False):
        print(json.dumps({"status": status, "approval_id": approval_id, "already_withdrawn": True,
                          "replaced_by": replaced}))
    else:
        print(f"Already withdrawn {approval_id} ({detail}); it can no longer run, nothing to reject")
    return 0


def _replacement_of(approval_id: str) -> str | None:
    """The request that replaced ``approval_id``, read from its withdrawal event, if any."""
    for event in _import_approval_store().get_history(approval_id):
        try:
            metadata = json.loads(event.get("metadata_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(metadata, dict) and metadata.get("replaced_by"):
            return metadata["replaced_by"]
    return None


def cmd_reject(args) -> int:
    """Reject one exact pending approval, or all pending approvals.

    With ``--all``: rejects every pending approval across all sessions.
    Exits 0 whether or not any approvals existed, 1 when one could not be
    rejected.

    Without ``--all``: requires the complete canonical approval_id. Short
    display labels and raw nonces are rejected. Exits 1 when not found.
    """
    reject_all = getattr(args, "all", False)
    reason = getattr(args, "reason", None)

    if reject_all:
        return _cmd_reject_all(args, reason)

    # Single-reject path
    supplied_id = getattr(args, "approval_id", None)
    if supplied_id is None:
        _print_error("APPROVAL_ID is required when --all is not specified.", args)
        return 1

    approval_id = _require_canonical_approval_id(supplied_id, args)
    if approval_id is None:
        return 1

    # Exact identity only, never enumeration/first-match.
    try:
        store = _import_approval_store()
        row = store.get_by_id(approval_id)
        if row is None or row.get("status") != "pending":
            return _reject_live_grant(args, approval_id)
        _withdraw(args, approval_id, "reject", verb="reject", reason=reason)
    except Exception as exc:
        _print_error(f"Failed to reject approval: {exc}", args)
        return 1

    msg = f"Rejected {approval_id}"
    if reason:
        msg += f" (reason: {reason})"
    if getattr(args, "json", False):
        print(json.dumps({"status": "rejected", "approval_id": approval_id, "reason": reason}))
    else:
        print(msg)
    return 0


def _withdrawer(args) -> tuple[str | None, str | None]:
    """The session and agent a withdrawal event names: the requester resolver's, never a made-up label."""
    session_id, agent_id = _requester_identity(args)
    return session_id or None, agent_id or None


def _withdraw(args, approval_id: str, action: str, *, verb: str, reason: str | None = None) -> str:
    """Withdraw one pending through the core under the resolved identity; return its new state."""
    from gaia.approvals import core

    session_id, agent_id = _withdrawer(args)
    return core.withdraw(
        approval_id, action=action, session_id=session_id, agent_id=agent_id,
        reason=reason, source=f"gaia approvals {verb}",
    )


def _cmd_reject_all(args, reason: str | None) -> int:
    """Reject all pending approvals across all sessions, or a dispatched turn's own.

    Each pending is rejected through the core's withdrawal. Exits 0 when the
    queue is empty.
    """
    try:
        # Bulk reject operates on the full queue regardless of liveness.
        raw = _scan_pending_shared(exclude_live_sessions=False)
    except Exception as exc:
        _print_error(f"Failed to load approvals: {exc}", args)
        return 1

    if not raw:
        if getattr(args, "json", False):
            print(json.dumps({"status": "ok", "rejected": 0, "ids": []}))
        else:
            print("No pending approvals to reject.")
        return 0

    rejected_ids, left, failed_ids = _reject_each(
        args, [pending.get("approval_id") or f"P-{pending.get('nonce', '')}" for pending in raw],
        verb="reject --all", reason=reason,
    )

    n = len(rejected_ids)
    if getattr(args, "json", False):
        payload: dict = {
            "status": "ok" if not failed_ids else "partial",
            "rejected": n,
            "ids": rejected_ids,
        }
        if reason:
            payload["reason"] = reason
        if left:
            payload.update(left=sum(left.values()), left_by=left, note=_left_note(left))
        if failed_ids:
            payload["failed"] = failed_ids
        print(json.dumps(payload))
    else:
        summary = f"Rejected {n} approval(s): {', '.join(rejected_ids)}"
        if reason:
            summary += f" (reason: {reason})"
        print(summary)
        if left:
            print(_left_note(left))
        if failed_ids:
            _print_error(f"Failed to reject: {', '.join(failed_ids)}", args)

    return 0 if not failed_ids else 1


def _reject_each(args, approval_ids: list, *, verb: str, reason: str | None = None) -> tuple[list, dict, list]:
    from gaia.approvals import core

    rejected, left, failed = [], {}, []
    for approval_id in approval_ids:
        try:
            _withdraw(args, approval_id, "reject", verb=verb, reason=reason)
            rejected.append(approval_id)
        except core.ForeignRequestError as exc:
            left[exc.owner] = left.get(exc.owner, 0) + 1
        except Exception:
            failed.append(approval_id)
    return rejected, left, failed


def _left_note(left: dict) -> str:
    whose = ", ".join(f"{count} of {owner}" for owner, count in sorted(left.items()))
    return (
        f"Left {sum(left.values())} pending request(s) this turn did not make ({whose}): rejecting "
        "them is the user's or the orchestrator's. A request of your own you withdraw by its id "
        "(gaia approvals reject <approval_id>); one you still need you hand to the user by closing "
        "APPROVAL_REQUEST with its approval_id."
    )


def _grants_dir_for_workspace(workspace: str | None):
    """Resolve the approvals grants directory for the given workspace path.

    When ``workspace`` is provided, returns
    ``<workspace>/.claude/cache/approvals/`` directly, bypassing the
    CLAUDE_PLUGIN_DATA / CWD-walk resolution used by ``_import_grants_dir``.
    When ``workspace`` is None, delegates to ``_import_grants_dir``.
    """
    if workspace is not None:
        return Path(workspace).resolve() / ".claude" / "cache" / "approvals"
    return _import_grants_dir()


def cmd_reject_all(args) -> int:
    """Reject all active pending approvals in one pass.

    Scans the DB for every pending approval and rejects each through the
    core's withdrawal.  This is the surface documented in the
    pending-approvals skill.

    Flags:
      --dry-run     Preview what would be rejected without writing changes.
      --workspace   Ignored: pending approvals live in the per-machine DB.
    """
    dry_run: bool = getattr(args, "dry_run", False)
    workspace: str | None = getattr(args, "workspace", None)

    if workspace is not None:
        import sys as _sys
        print(
            f"Note: --workspace is ignored; pending approvals are stored in "
            f"~/.gaia/gaia.db (per-machine DB), not in the workspace FS.",
            file=_sys.stderr,
        )

    try:
        raw_pending = _scan_pending_shared(exclude_live_sessions=False)
        raw: list = [
            {
                "approval_id": p.get("approval_id") or f"P-{p.get('nonce', '')}",
                "command": p.get("command", ""),
            }
            for p in raw_pending
        ]
    except Exception as exc:
        _print_error(f"Failed to load approvals: {exc}", args)
        return 1

    if not raw:
        print("No active pendings -- nothing to reject.")
        return 0

    if dry_run:
        from gaia.approvals import core

        own, left = [], {}
        for item in raw:
            try:
                core.require_own_turn(item["approval_id"])
                own.append(item)
            except core.ForeignRequestError as exc:
                left[exc.owner] = left.get(exc.owner, 0) + 1
        print("[dry-run] would reject:")
        for item in own:
            cmd_preview = item["command"][:60]
            print(f"  {item['approval_id']}  {cmd_preview}")
        print(f"\n{len(own)} pending(s) would be rejected.")
        if left:
            print(_left_note(left))
        return 0

    rejected_ids, left, failed_ids = _reject_each(
        args, [item["approval_id"] for item in raw], verb="reject-all",
    )

    n = len(rejected_ids)
    if n > 0:
        print(f"{n} pending(s) rejected: {', '.join(rejected_ids)}")
    if left:
        print(_left_note(left))
    if failed_ids:
        _print_error(f"Failed to reject: {', '.join(failed_ids)}", args)

    return 0 if not failed_ids else 1


def cmd_clean(args) -> int:
    """Remove expired approvals and grants from the DB.

    All pending approvals and grants live in gaia.db.  Expired DB pending rows
    (status='pending', older than 24h TTL)
    are expired through the core's withdrawal, recording the expiry reason.
    Expired approval_grants rows (status='PENDING', past expires_at) are
    transitioned to 'EXPIRED'.
    """
    dry_run = getattr(args, "dry_run", False)

    if dry_run:
        # Count DB rows that would be cleaned (pending rows older than 24h).
        db_expired = 0
        try:
            store = _import_approval_store()
            rows = store.list_pending(all_sessions=True)
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc)
            for row in rows:
                created_at_str = row.get("created_at", "")
                if created_at_str:
                    try:
                        created_dt = datetime.strptime(
                            created_at_str, "%Y-%m-%dT%H:%M:%SZ"
                        ).replace(tzinfo=timezone.utc)
                        age_hours = (now - created_dt).total_seconds() / 3600
                        if age_hours > 24:
                            db_expired += 1
                    except (ValueError, TypeError):
                        pass
        except Exception:
            pass

        # Count expired DB grant rows.
        db_expired_grants = _count_expired_db_grants()

        would_remove = db_expired + db_expired_grants
        msg = f"Dry run: {db_expired} expired DB pending(s) + {db_expired_grants} expired DB grant(s)"
        if getattr(args, "json", False):
            print(json.dumps({
                "dry_run": True,
                "would_remove": would_remove,
                "db_expired": db_expired,
                "db_expired_grants": db_expired_grants,
                "message": msg,
            }))
        else:
            print(msg)
        return 0

    # Real cleanup.
    db_cleaned = 0
    try:
        store = _import_approval_store()
        rows = store.list_pending(all_sessions=True)
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        for row in rows:
            created_at_str = row.get("created_at", "")
            if not created_at_str:
                continue
            try:
                created_dt = datetime.strptime(
                    created_at_str, "%Y-%m-%dT%H:%M:%SZ"
                ).replace(tzinfo=timezone.utc)
                age_hours = (now - created_dt).total_seconds() / 3600
                if age_hours > 24:
                    try:
                        _withdraw(args, row["id"], "expire", verb="clean")
                        db_cleaned += 1
                    except Exception:
                        pass
            except (ValueError, TypeError):
                pass
    except Exception as exc:
        _print_error(f"DB cleanup failed: {exc}", args)

    # Expire DB grant rows past their deadline. Delegated to the writer's sweep
    # rather than reproduced, so the TTL-less plan-first rows are reached too.
    db_grants_expired = 0
    try:
        db_grants_expired = _import_writer().cleanup_expired_db_grants()
    except Exception:
        pass

    total = db_cleaned + db_grants_expired
    if getattr(args, "json", False):
        print(json.dumps({
            "status": "ok",
            "cleaned": total,
            "db_cleaned": db_cleaned,
            "db_grants_expired": db_grants_expired,
        }))
    else:
        print(f"Cleaned {db_cleaned} expired DB pending(s) and {db_grants_expired} expired DB grant(s).")
    return 0


def _count_expired_db_grants() -> int:
    """Count the PENDING grant rows a real ``clean`` would mark EXPIRED."""
    try:
        return _import_writer().count_expired_db_grants()
    except Exception:
        return 0


def cmd_stats(args) -> int:
    """Show approval system statistics from the DB.

    All pending approvals and grants live in gaia.db.  ``states`` and
    ``outcomes`` count each approval's reading
    (gaia.approvals.reading): a replaced or expired request is not counted
    revoked, and a call with no result or an old Stop-sweep failure is not
    counted failed. ``revoked`` and ``rejected`` are those derived counts;
    ``pending_all_sessions`` and the verb breakdown still count every row
    stored as pending.
    """
    db_pending = 0
    verb_counts: dict = {}
    states: dict = {}
    outcomes: dict = {}
    try:
        store = _import_approval_store()
        all_rows = _with_reading(store.list_all(limit=1000))
        for row in all_rows:
            states[row["state"]] = states.get(row["state"], 0) + 1
            if row["outcome"]:
                outcomes[row["outcome"]] = outcomes.get(row["outcome"], 0) + 1
            if row.get("status") == "pending":
                db_pending += 1
                # Extract verb from payload for breakdown.
                payload_json = row.get("payload_json") or "{}"
                try:
                    payload = json.loads(payload_json)
                    operation = payload.get("operation", "")
                    verb = "unknown"
                    if ": " in operation:
                        verb = operation.rsplit(": ", 1)[-1].strip()
                    verb_counts[verb] = verb_counts.get(verb, 0) + 1
                except Exception:
                    pass
    except Exception as exc:
        _print_error(f"Failed to query DB statistics: {exc}", args)
        return 1

    # Active DB grants.
    db_active_grants = 0
    try:
        writer = _import_writer()
        db_grants = writer.list_approval_grants(limit=500)
        db_active_grants = len(db_grants)
    except Exception:
        pass

    stats = {
        "pending_all_sessions": db_pending,
        "approved": states.get("approved", 0),
        "rejected": states.get("rejected", 0),
        "revoked": states.get("revoked", 0),
        "active_db_grants": db_active_grants,
        "verb_breakdown": verb_counts,
        "states": dict(sorted(states.items())),
        "outcomes": dict(sorted(outcomes.items())),
    }

    if getattr(args, "json", False):
        print(json.dumps(stats, indent=2))
        return 0

    print("Approval System Stats")
    print("---------------------")
    print(f"  Pending (all sessions) : {stats['pending_all_sessions']}")
    for state in ("pending", "orphaned", "expired", "approved", "rejected", "revoked", "replaced"):
        print(f"  {state.capitalize():<23}: {states.get(state, 0)}")
    for outcome, title in (
        ("executed", "Executed"), ("failed", "Failed"), ("no_result", "No result"),
        ("in_flight", "In flight"), ("legacy_executed", "Executed (legacy)"),
        ("legacy_failed", "Failed (legacy)"),
    ):
        print(f"  {title:<23}: {outcomes.get(outcome, 0)}")
    print(f"  Active DB grants       : {stats['active_db_grants']}")
    if verb_counts:
        print("  Verb breakdown (pending):")
        for verb, cnt in sorted(verb_counts.items(), key=lambda x: -x[1]):
            print(f"    {verb:<16} {cnt}")
    return 0


def _print_error(msg: str, args=None) -> None:
    """Print error in the appropriate format."""
    if args and getattr(args, "json", False):
        print(json.dumps({"error": msg}))
    else:
        print(f"Error: {msg}", file=sys.stderr)


def _import_approval_store():
    """Import gaia.approvals.store lazily to allow mocking in tests."""
    from gaia.approvals import store
    return store


def _import_approval_display():
    """Import gaia.approvals.display lazily."""
    from gaia.approvals import display
    return display


def _read(approval_ids) -> dict:
    """Each approval's reading (gaia.approvals.reading), keyed by id, with the registry's live sessions."""
    from gaia.approvals import reading

    return reading.read_ids(approval_ids, live=reading.live_sessions())


def _with_reading(rows: list) -> list:
    """Attach each ``approvals`` row's derived ``state`` and ``outcome`` to it, in place."""
    readings = _read(row.get("id") for row in rows)
    for row in rows:
        reading = readings.get(row.get("id"), {})
        row["state"] = reading.get("state")
        row["outcome"] = reading.get("outcome")
    return rows


def _not_pending(approval: dict) -> str:
    """Why a non-pending approval cannot be presented or decided, naming its derived state."""
    approval_id = approval.get("id", "")
    state = _read([approval_id]).get(approval_id, {}).get("state") or approval.get("status")
    return f"Approval {approval_id} is {state}, not pending"


def _scope_session(args) -> str:
    """``--session``, else the host session, resolved like ``_requester_identity`` so a dispatched agent's request lists with its dispatcher."""
    from gaia.agent_identity import host_session_from_env

    return getattr(args, "session", None) or host_session_from_env()


def cmd_pending(args) -> int:
    """Show this session's live pending approvals, with a trailer counting what the scope hides."""
    from gaia.approvals.reading import scope_trailer, session_scope

    try:
        store = _import_approval_store()
        rows = _with_reading(store.list_pending(all_sessions=True))
    except Exception as exc:
        _print_error(f"Failed to query pending approvals: {exc}", args)
        return 1
    shown, tally = session_scope(
        rows, _scope_session(args),
        all_sessions=getattr(args, "all_sessions", False),
        include_stale=getattr(args, "include_stale", False),
    )

    if getattr(args, "json", False):
        print(json.dumps(shown, indent=2, default=str))
        return 0

    display = _import_approval_display()
    display.print_approvals_table(shown)
    print(scope_trailer(tally))
    return 0


def _resolve_approval_id(raw_id: str) -> str:
    """Normalize a raw approval_id input by trimming surrounding whitespace.

    The input is passed through unchanged otherwise. Pending lookup accepts
    only the canonical full id; trimming is not a translation from a display
    label or raw nonce into machine identity.
    """
    return raw_id.strip()


def _grant_row_for(approval_id: str) -> dict | None:
    """Read the approval_grants row an approval armed, when it armed one.

    Two rows describe one approval: ``approvals`` holds the decision the user
    made, ``approval_grants`` holds whether that decision is still usable. A
    detail view built from the first alone answers "was this approved?" with
    ``approved`` for a capability whose window closed minutes later.
    """
    try:
        writer = _import_writer()
        for row in writer.list_approval_grants(limit=1000):
            if row.get("approval_id") == approval_id:
                return row
    except Exception:
        return None
    return None


def cmd_show_v2(args) -> int:
    """Show full detail for an approval from the new approvals table.

    Looks up the full canonical id by exact equality. The fallback preserves
    exact legacy grant-id lookup only; it does not introduce pending-prefix
    matching.

    Renders the grant plane alongside the decision -- grant_state, expires_at
    and whether the window is still open -- because those live in
    ``approval_grants``. ``--consent-surface`` prints the signature surface of
    a pending approval as JSON instead (exclusive with ``--json``).

    Exits 0 on success, 1 when not found.
    """
    raw_id = _require_canonical_approval_id(args.approval_id, args)
    if raw_id is None:
        return 1
    output_json = getattr(args, "json", False)
    consent_surface = getattr(args, "consent_surface", False)
    if output_json and consent_surface:
        _print_error("--json and --consent-surface are mutually exclusive.", args)
        return 1

    try:
        store = _import_approval_store()
        approval = store.get_by_id(raw_id)
        if approval is None:
            if consent_surface:
                _print_error(f"No pending approval found for ID: {raw_id}", args)
                return 1
            # Fall back to old show command.
            return cmd_show(args)
        if consent_surface:
            return _print_consent_presentation(approval, args)
        events = store.get_history(raw_id)
    except Exception as exc:
        if consent_surface:
            _print_error(f"Failed to load pending approval: {exc}", args)
            return 1
        # Try old path on error.
        try:
            return cmd_show(args)
        except Exception:
            _print_error(f"Failed to load approval: {exc}", args)
            return 1

    grant = _grant_row_for(raw_id)
    reading = _read([raw_id]).get(raw_id)

    if output_json:
        print(json.dumps(
            {"approval": approval, "events": events, "grant": grant, "reading": reading},
            indent=2,
            default=str,
        ))
        return 0

    display = _import_approval_display()
    display.print_approval_detail(approval, events, grant=grant, reading=reading)
    return 0


def _signature_surface(payload: dict, approval_id: str) -> dict:
    """Return the signature both hosts show: one question per command and its Details re-ask, with their texts."""
    from gaia.approvals import surface

    rendered = surface.render(payload, approval_id)
    return {
        "approval_id": approval_id,
        "text": rendered.text,
        "questions": list(rendered.questions),
        "details": rendered.details,
        "details_questions": list(rendered.details_questions),
    }


def _opencode_question(approval_id: str, details: bool) -> dict:
    """The question-tool input the OpenCode plugin replaces with one signature's questions.

    It carries only the approval id, plus `` details`` for the Details re-ask:
    the form ``orchestratorAsks`` in ``opencode/plugin.ts`` recognises. Header
    and option only satisfy the host's question schema; the plugin discards them.
    """
    return {
        "question": f"{approval_id} details" if details else approval_id,
        "header": "Gaia",
        "options": [{"label": "OK", "description": "Gaia fills this question in"}],
    }


def _in_opencode() -> bool:
    return bool(os.environ.get("GAIA_HOST_SESSION_ID"))


def _session_pending_ids(args) -> list[str] | None:
    from gaia.approvals import core
    from gaia.approvals.surface import BATCH_MAX

    if _in_opencode():
        _print_error("in OpenCode, name the approval ids your specialists returned", args)
        return None
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDE_SESSION_ID")
    if not session_id:
        _print_error("no Claude Code session in this shell; name the approval ids to ask", args)
        return None
    pending = core.pending_in_session(session_id)
    if not pending:
        _print_error(f"no pending signature in session {session_id}", args)
        return None
    if len(pending) > BATCH_MAX:
        print(
            f"{len(pending) - BATCH_MAX} more signatures stay pending; "
            "run gaia approvals question again after this answer",
            file=sys.stderr,
        )
    return pending[:BATCH_MAX]


def cmd_question(args) -> int:
    """Print the question-tool input that asks pending signatures, and nothing else.

    In Claude Code it asks one question per signature, at most 4, or with
    ``--details`` each signature's Details question, and records which
    signature it handed out at which slot, so the
    PreToolUse hook tells apart two pending signatures that render alike.
    In an OpenCode shell, marked by ``GAIA_HOST_SESSION_ID``, the same batch
    is checked but each signature is carried only by its id, one placeholder
    per signature, because there the plugin writes every signature's
    questions into the call itself; like the plugin, it refuses two
    signatures requested by the same specialist session in one call.
    """
    from gaia.approvals import core

    opencode = _in_opencode()
    approval_ids = []
    for raw_id in args.approval_ids:
        approval_id = _require_canonical_approval_id(raw_id, args)
        if approval_id is None:
            return 1
        approval_ids.append(approval_id)
    if not approval_ids:
        approval_ids = _session_pending_ids(args)
        if approval_ids is None:
            return 1
    try:
        if opencode:
            surfaces = core.question_batch(approval_ids, one_per_session=True, per_command=True)
        else:
            surfaces = core.hand_out_question(approval_ids, session_id="", agent_id="")
    except core.SealError as exc:
        _print_error(str(exc), args)
        return 1
    details = getattr(args, "details", False)
    if opencode:
        questions = [_opencode_question(approval_id, details) for approval_id in approval_ids]
    else:
        questions = [
            question
            for s in surfaces
            for question in (s.details_questions if details else s.questions)
        ]
    print(json.dumps({"questions": questions}, ensure_ascii=False))
    return 0


def _print_consent_presentation(approval: dict, args) -> int:
    """Print the signature surface of one pending approval as JSON."""
    approval_id = approval.get("id", "")
    status = approval.get("status")
    if status != "pending":
        _print_error(
            f"Consent surface requires a pending approval; {approval_id} is {status or 'unknown'}.",
            args,
        )
        return 1

    try:
        payload = json.loads(approval.get("payload_json") or "")
        if not isinstance(payload, dict):
            raise ValueError("sealed payload is not a JSON object")
        presentation = _signature_surface(payload, approval_id)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        _print_error(f"Cannot render consent surface for {approval_id}: {exc}", args)
        return 1

    print(json.dumps(presentation, indent=2, ensure_ascii=False))
    return 0


def cmd_history_single(args) -> int:
    """Show the event chain for a single approval (by id).

    Exits 0 on success, 1 when not found.
    """
    raw_id = _require_canonical_approval_id(args.approval_id, args)
    if raw_id is None:
        return 1
    output_json = getattr(args, "json", False)

    try:
        store = _import_approval_store()
        approval = store.get_by_id(raw_id)
        if approval is None:
            _print_error(f"No approval found for id: {raw_id}", args)
            return 1
        events = store.get_history(raw_id)
    except Exception as exc:
        _print_error(f"Failed to load events: {exc}", args)
        return 1

    if output_json:
        print(json.dumps({"approval_id": raw_id, "events": events}, indent=2, default=str))
        return 0

    print(f"Event chain for approval {raw_id}:")
    display = _import_approval_display()
    display.print_events_table(events)
    return 0


def cmd_revoke(args) -> int:
    """Revoke an approval, auto-detecting which store owns it.

    First looks the id up in the ``approvals`` table. If found and
    ``pending``, withdraws it as revoked (a REVOKED event, status 'revoked').
    Otherwise -- the id is unknown to the decision log, or the decision was
    already taken -- falls through to the grant path (:func:`_revoke_grant`),
    which closes the capability in ``approval_grants``.

    An already-decided approval is closable here: an approved grant that no
    execution consumed is still live. What is closed is the ability to USE the
    approval; the recorded decision itself is never rewritten.

    With ``--yes``, skips the interactive confirmation prompt.
    Exits 0 on success, 1 on error.
    """
    raw_id = _require_canonical_approval_id(args.approval_id, args)
    if raw_id is None:
        return 1
    skip_confirm = getattr(args, "yes", False)

    try:
        store = _import_approval_store()
        approval = store.get_by_id(raw_id)
    except Exception as exc:
        _print_error(f"Failed to look up approval: {exc}", args)
        return 1

    if approval is None:
        # Fall back to legacy grant revoke if not found in new table.
        return _revoke_grant(args)

    current_status = approval.get("status", "?")
    if current_status != "pending":
        return _revoke_grant(args)

    if not skip_confirm:
        display = _import_approval_display()
        print(f"Revoke approval {raw_id}?")
        print(f"  Status  : {current_status}")
        op = ""
        payload_json = approval.get("payload_json")
        if payload_json:
            try:
                payload = json.loads(payload_json)
                op = payload.get("operation") or payload.get("exact_content") or ""
            except (json.JSONDecodeError, TypeError):
                pass
        if op:
            print(f"  Command : {op}")
        try:
            confirm = input("Confirm revoke? [y/N] ").strip().lower()
        except EOFError:
            confirm = "n"
        if confirm not in ("y", "yes"):
            print("Revoke cancelled.")
            return 0

    try:
        _withdraw(args, raw_id, "revoke", verb="revoke", reason=getattr(args, "reason", None))
    except ValueError as exc:
        _print_error(str(exc), args)
        return 1
    except Exception as exc:
        _print_error(f"Revoke failed: {exc}", args)
        return 1

    print(f"Revoked {raw_id}")
    return 0


def cmd_approve(args) -> int:
    """Approve a pending approval (cross-session).

    A user in any session can approve a pending approval created in any
    other session on the same machine. Inserts an APPROVED event and
    updates status to 'approved'.

    With ``--yes``, skips the interactive confirmation prompt.
    Exits 0 on success, 1 on error.
    """
    raw_id = _require_canonical_approval_id(args.approval_id, args)
    if raw_id is None:
        return 1
    skip_confirm = getattr(args, "yes", False)
    output_json = getattr(args, "json", False)

    try:
        store = _import_approval_store()
        approval = store.get_by_id(raw_id)
    except Exception as exc:
        _print_error(f"Failed to look up approval: {exc}", args)
        return 1

    if approval is None:
        _print_error(f"No approval found for id: {raw_id}", args)
        return 1

    current_status = approval.get("status", "?")
    if current_status not in {"pending", "approved"}:
        _print_error(
            f"Cannot approve approval {raw_id}: status is {current_status!r}",
            args,
        )
        return 1

    if not skip_confirm:
        print(f"Approve {raw_id}?")
        payload_json = approval.get("payload_json")
        if payload_json:
            try:
                payload = json.loads(payload_json)
                op = payload.get("exact_content") or payload.get("operation") or ""
                if op:
                    print(f"  Command : {op}")
                risk = payload.get("risk_level")
                if risk:
                    print(f"  Risk    : {risk}")
            except (json.JSONDecodeError, TypeError):
                pass
        try:
            confirm = input("Confirm approve? [y/N] ").strip().lower()
        except EOFError:
            confirm = "n"
        if confirm not in ("y", "yes"):
            print("Approval cancelled.")
            return 0

    session_id = os.environ.get("CLAUDE_SESSION_ID") or "cli-session"
    try:
        store = _import_approval_store()
        activation = store.activate_approval_atomically(
            raw_id,
            approver_session=session_id,
            agent_id=approval.get("agent_id"),
        )
        if not activation.success:
            raise ValueError(activation.reason)
    except ValueError as exc:
        _print_error(str(exc), args)
        return 1
    except Exception as exc:
        _print_error(f"Approve failed: {exc}", args)
        return 1

    if output_json:
        print(json.dumps({"status": "approved", "approval_id": raw_id}))
    else:
        print(f"Approved {raw_id}")
    return 0


def _requester_identity(args) -> tuple[str, str]:
    """Resolve the requesting session and agent: the dispatch env, else explicit flags.

    The OpenCode plugin exports ``GAIA_HOST_SESSION_ID`` to a dispatched
    shell, Claude Code exports ``CLAUDE_CODE_SESSION_ID``, Codex
    ``CODEX_SESSION_ID``, and the agent is the exported or bound
    ``GAIA_DISPATCH_AGENT``; neither is guessed. In a dispatched shell
    ``--agent-id``/``--session-id`` are refused: the hook matches the retry
    against the dispatch identity, so a grant sealed under a flag's identity
    could never be consumed.
    """
    from gaia.agent_identity import canonical_agent_name, dispatch_agent_from_env, host_session_from_env

    dispatch_agent = dispatch_agent_from_env()
    flags = [
        flag for flag, attr in (("--agent-id", "agent_id"), ("--session-id", "session_id"))
        if getattr(args, attr, None)
    ]
    if dispatch_agent and flags:
        raise ValueError(
            f"drop {' and '.join(flags)}: this shell already runs as {dispatch_agent!r} "
            "(GAIA_DISPATCH_AGENT), and Gaia seals the request under that identity "
            "so the retry can consume it"
        )
    session_id = getattr(args, "session_id", None) or host_session_from_env()
    agent_id = canonical_agent_name(getattr(args, "agent_id", None)) or dispatch_agent
    return session_id, agent_id


def _requesting_turn() -> str:
    from gaia.agent_identity import CALLER_FLAG, bound_caller, dispatch_agent_from_env

    if not bound_caller() and dispatch_agent_from_env():
        raise ValueError(
            f"this shell runs a dispatched turn and the request names no {CALLER_FLAG}, so no turn "
            f"could spend its signature; run it again with {CALLER_FLAG} <your turn id>"
        )
    return bound_caller()


def _sealed_elsewhere_lines(steps: list, requested_from: str) -> list[dict]:
    from gaia.approvals.core import is_signed, sealed_invocation

    return [
        {"index": index, "invocation": sealed_invocation(step["cwd"], step["command"])}
        for index, step in enumerate(steps)
        if is_signed(step) and step.get("cwd") and step["cwd"] != requested_from
    ]


def _per_command(args, flag: str, commands: list) -> list:
    """Align an optional per-command flag with the commands: one value per --command."""
    values = list(getattr(args, flag, None) or [])
    if not values:
        return [None] * len(commands)
    if len(values) != len(commands):
        raise ValueError(f"pass one --{flag} per --command, in the same order")
    return values


def _request_set_items(args) -> list[dict]:
    """Pair each --command with its --cwd, --expect-exit, --does and --impact declarations.

    One --cwd applies to every command; N --cwd flags align with N commands,
    and each must be an existing directory, or no call could ever run there.
    --expect-exit takes ``POSITION=CODE[,CODE]`` with 1-based positions; a
    position named twice accumulates its codes.
    --does and --impact, when given, come once per command.
    """
    from gaia.approvals.core import _MAX_EXIT_CODE

    commands = list(args.command)
    cwds = [os.path.abspath(cwd) for cwd in getattr(args, "cwd", None) or [os.getcwd()]]
    if len(cwds) == 1:
        cwds = cwds * len(commands)
    if len(cwds) != len(commands):
        raise ValueError("pass one --cwd for all commands or one per --command")
    missing = [cwd for cwd in cwds if not os.path.isdir(cwd)]
    if missing:
        raise ValueError(f"--cwd {missing[0]} is not an existing directory")
    unenterable = [cwd for cwd in cwds if not os.access(cwd, os.X_OK)]
    if unenterable:
        raise ValueError(f"--cwd {unenterable[0]} cannot be entered by this shell")
    does = _per_command(args, "does", commands)
    impacts = _per_command(args, "impact", commands)
    expected: dict[int, list[int]] = {}
    for spec in getattr(args, "expect_exit", None) or []:
        position, _, codes = spec.partition("=")
        if not position.isdigit() or not 1 <= int(position) <= len(commands) or not codes:
            raise ValueError(f"--expect-exit {spec!r} must be POSITION=CODE[,CODE] for a listed command")
        listed = codes.split(",")
        if not all(code.isdecimal() and 1 <= int(code) <= _MAX_EXIT_CODE for code in listed):
            raise ValueError(
                f"--expect-exit {spec!r}: every code must be a non-zero integer 1-{_MAX_EXIT_CODE}"
            )
        expected.setdefault(int(position) - 1, []).extend(int(code) for code in listed)
    return [
        {
            "command": command, "cwd": cwd,
            "expect_exit": expected.get(index, []),
            "does": does[index], "impact": impacts[index],
        }
        for index, (command, cwd) in enumerate(zip(commands, cwds))
    ]


def cmd_audit_secrets(args) -> int:
    """Count, read-only, the stored approval text that carries a clear secret; ``--emit-sql`` prints the scrub."""
    from gaia.approvals import secret_audit
    from gaia.paths.resolver import db_path

    path = args.db or str(db_path())
    con = secret_audit.open_read_only(path)
    try:
        findings = list(secret_audit.scan(con))
        if args.emit_sql:
            print(secret_audit.scrub_sql(con, findings), end="")
            return 0
    finally:
        con.close()
    rows = [{"table": f.table, "key": f.key, "column": f.column} for f in findings]
    if getattr(args, "json", False):
        print(json.dumps({"db": path, "count": len(rows), "findings": rows}))
    else:
        print(f"{len(rows)} stored value(s) carry a clear secret in {path}")
        for row in rows:
            print(f"  {row['table']}.{row['column']} {row['key']}")
    return 0


def cmd_request_set(args) -> int:
    """Validate and persist a plan-first COMMAND_SET approval request.

    Sealed by gaia.approvals.core.request_command_set, which refuses the
    request when a phrase is missing and names it: ``--what`` (the Detail)
    and ``--question``; ``--does`` and ``--impact`` per command are optional. Each
    command carries its ``--cwd`` and ``--expect-exit`` declarations, and the
    requester is the explicit ``--session-id``/``--agent-id`` or the dispatch
    environment. ``steps`` in the output lists every step in order, an
    unsigned one marked ``"signed": false``; ``command_set`` only the signed;
    ``run_as`` the cd line of each signed step sealed outside the requester's folder.

    ``--rollback`` is required too: how to undo the set, or a sentence
    saying it cannot be undone; so are ``--verification``, how the result is
    checked, and ``--shared-state``, whether the set rewrites state others
    rely on. Each item seals the content of the files its command runs or
    reads. The requester's automatic pendings the set covers are withdrawn
    and listed.
    """
    try:
        from gaia.approvals import core, form_question
        from gaia.approvals.surface import command_cap
        from gaia.path_shells import on_codex
        session_id, agent_id = _requester_identity(args)
        items = _request_set_items(args)
        approval_id = core.request_command_set(
            items,
            what=getattr(args, "what", None),
            session_id=session_id,
            agent_id=agent_id,
            question=getattr(args, "question", None),
            rollback=getattr(args, "rollback", None),
            verification=getattr(args, "verification", None),
            shared_state=getattr(args, "shared_state", None),
            rationale=args.rationale,
            on_failure=getattr(args, "on_failure", None),
            requested_from=os.getcwd(),
            turn=_requesting_turn(),
            command_cap=command_cap(_in_opencode()),
            check=form_question.check_request if on_codex() else None,
        )
        sealed = json.loads(_import_approval_store().get_by_id(approval_id)["payload_json"])
        replaced = core.replaced_by(approval_id)
    except Exception as exc:
        _print_error(f"COMMAND_SET request rejected: {exc}", args)
        return 1
    items = sealed["command_set"]
    steps = sealed["items"]
    elsewhere = _sealed_elsewhere_lines(steps, sealed.get("requested_from") or os.getcwd())
    result = {
        "status": "pending", "approval_id": approval_id, "command_set": items,
        "steps": steps, "replaced": replaced, "run_as": elsewhere,
    }
    if args.json:
        print(json.dumps(result))
    else:
        unsigned = len(steps) - len(items)
        print(
            f"Requested {approval_id} for {len(items)} ordered T3 commands"
            + (f" and {unsigned} unsigned steps shown in position" if unsigned else "")
        )
        for line in elsewhere:
            print(f"  step [{line['index']}] is sealed for another folder; run it as: {line['invocation']}")
        _print_replaced(replaced)
    return 0


def cmd_request_file_write(args) -> int:
    """Proactively seal the phrases, rollback and verification for a protected-path write.

    Mints through gaia.approvals.core.request_file_write, which refuses the
    request when ``--what``, ``--question``, ``--does``, ``--impact`` or
    ``--rollback`` is missing and names it. The later attempt by the same session and agent
    reuses THIS pending, and it replaces the phraseless request a reactive
    Write/Edit block sealed for the same path.
    """
    path = (args.path or "").strip()
    if not path or not os.path.isabs(path):
        _print_error("--path must be an absolute file path", args)
        return 1
    try:
        from gaia.approvals import core
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "hooks"))
        from modules.security.protected_paths import resolved_write_target
        session_id, agent_id = _requester_identity(args)
        approval_id = core.request_file_write(
            resolved_write_target(path),
            session_id=session_id,
            agent_id=agent_id,
            what=getattr(args, "what", None),
            question=getattr(args, "question", None),
            does=getattr(args, "does", None),
            impact=args.impact,
            rollback=args.rollback,
            verification=args.verification,
            turn=_requesting_turn(),
        )
        replaced = core.replaced_by(approval_id)
    except Exception as exc:
        _print_error(f"File-write request rejected: {exc}", args)
        return 1
    result = {"status": "pending", "approval_id": approval_id, "path": path, "replaced": replaced}
    if args.json:
        print(json.dumps(result))
    else:
        print(f"Requested {approval_id} for file write: {path}")
        _print_replaced(replaced)
    return 0


def _print_replaced(replaced: list[str]) -> None:
    """Tell the requester which of its requests and grants this request retired, so none is withdrawn twice."""
    for old in replaced:
        print(f"Withdrew {old}: replaced by this request")


def _opencode_binding(
    args, *, allow_approved: bool = False
) -> tuple[dict | None, str | None]:
    """Require matching presentations to agree on the approval's owning session.

    An approval whose row names no session was never presented (presentation
    refuses it), so a NULL owner passes here only to reach the "no matching
    presentation" outcome instead of being refused as foreign.
    """
    approval_id = _resolve_approval_id(args.approval_id)
    if not _is_canonical_approval_id(approval_id):
        return None, (
            "Approval lookup requires the canonical approval_id P-<32 lowercase hex>; "
            "short display labels and raw nonces are not lookup keys."
        )
    session_id = args.session_id.strip()
    call_id = args.call_id.strip()
    token = args.token.strip()
    if not session_id or not call_id or not token:
        return None, "session ID, call ID, and token are required"

    try:
        store = _import_approval_store()
        approval = store.get_by_id(approval_id)
    except Exception as exc:
        return None, f"Failed to load approval: {exc}"

    if approval is None:
        return None, f"No approval found for id: {approval_id}"
    accepted_statuses = {"pending", "approved"} if allow_approved else {"pending"}
    if approval.get("status") not in accepted_statuses:
        return None, _not_pending(approval)
    owner = approval.get("session_id")
    if owner is not None and owner != session_id:
        return None, "OpenCode session does not own this approval"

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    try:
        events = store.get_history(approval_id)
    except Exception as exc:
        return None, f"Failed to load approval history: {exc}"
    matched = False
    for event in reversed(events):
        if event.get("event_type") != "SHOWN":
            continue
        try:
            metadata = json.loads(event.get("metadata_json") or "{}")
        except (json.JSONDecodeError, TypeError):
            continue
        if (
            metadata.get("host") == "opencode"
            and metadata.get("call_id") == call_id
            and hmac.compare_digest(metadata.get("token_sha256", ""), token_hash)
        ):
            if event.get("session_id") != session_id:
                return None, "Contradictory OpenCode permission presentation session"
            matched = True
    if matched:
        return approval, None
    return None, "No matching OpenCode permission presentation exists"


def _opencode_presentation(
    approval: dict, session_id: str, call_id: str, *, signature: str | None = None,
) -> dict:
    """Build what OpenCode asks for one pending approval, composed by Gaia alone.

    ``signature`` is the renderer's surface as OpenCode shows it: one
    one-line question per command, and its Details re-ask, each with its
    header and options; nothing is posted outside the question. The
    ``signature`` letter names this approval inside a call that mixes several,
    exactly as ``surface.render_batch`` heads them.
    ``metadata`` binds the retry to the sealed commands. A payload that cannot
    be rendered returns ``presentation_error`` instead, and the plugin opens no
    question it cannot fill in full.
    """
    approval_id = approval.get("id") or ""
    try:
        from gaia.approvals import surface

        presentation = _import_consent_presentation()
        consent = _import_consent_events()
        binding = consent.binding_from_mapping(
            {
                "agent_id": approval.get("agent_id") or "opencode-plugin",
                "session_id": session_id,
                "call_id": call_id,
            }
        )
        sealed_payload = json.loads(approval.get("payload_json") or "{}")
        envelope = presentation.envelope_from_sealed_payload(
            sealed_payload,
            approval_id=approval_id,
            binding=binding,
        )
        rendered = surface.render_at(
            sealed_payload, approval_id, 1, surface.question_count(sealed_payload),
            signature=signature,
        )
        strip = ("question", "header", "options")
        return {
            "signature": {
                "questions": [{key: q[key] for key in strip} for q in rendered.questions],
                "details_questions": [
                    {key: q[key] for key in strip} for q in rendered.details_questions
                ],
            },
            "metadata": presentation.native_metadata(envelope),
        }
    except Exception as exc:
        return {"presentation_error": str(exc)}


def _opencode_presentation_refusal(args) -> str | None:
    """Why this presentation may not record SHOWN, or ``None`` when it may.

    The requester is sealed when the request is made, so a presentation
    must name that same session and agent. Only the orchestrator opens the
    question: the plugin runs this from the orchestrator's question call,
    naming the sealed requester and passing the orchestrator's session as the
    presenter. A pending with no requester is never adopted -- it is only
    shown by the readers -- and a request lacking its requester's phrases is
    never shown at all.
    """
    approval_id = _resolve_approval_id(args.approval_id)
    try:
        approval = _import_approval_store().get_by_id(approval_id)
    except Exception as exc:
        return f"Failed to load approval: {exc}"
    if approval is None:
        return f"Approval {approval_id} is not pending"
    if approval.get("status") != "pending":
        return _not_pending(approval)
    if not approval.get("session_id"):
        return (
            f"Approval {approval_id} has no requesting session; it is shown by "
            "the readers and never presented"
        )
    if approval["session_id"] != args.session_id.strip():
        return "OpenCode presentation must come from the requesting session"
    if approval.get("agent_id") != args.agent_id.strip():
        return "OpenCode presentation must come from the requesting agent"
    try:
        from gaia.approvals.core import SealError, check_presentable

        check_presentable(json.loads(approval.get("payload_json") or "{}"))
    except SealError as exc:
        return str(exc)
    return None


def cmd_opencode_present(args) -> int:
    """Record an OpenCode-native presentation before requesting user consent.

    Refused, with no SHOWN recorded, whenever
    :func:`_opencode_presentation_refusal` names a reason. ``--preview`` passes
    the same checks and prints the presentation without recording SHOWN: the
    plugin puts its questions into the orchestrator's call, and records SHOWN
    only once the host has asked them.
    """
    refusal = _opencode_presentation_refusal(args)
    if refusal is not None:
        _print_error(refusal, args)
        return 1
    if getattr(args, "preview", False):
        approval_id = _resolve_approval_id(args.approval_id)
        approval = _import_approval_store().get_by_id(approval_id)
        print(json.dumps({
            "status": "previewed",
            "approval_id": approval_id,
            **_opencode_presentation(approval, args.session_id.strip(), args.call_id.strip()),
        }))
        return 0
    approval, error = _opencode_binding(args)
    if approval is not None:
        # A matching event already exists. Presentation is idempotent so plugin
        # reloads do not create a second UI request for the same tool call.
        if getattr(args, "json", False):
            print(json.dumps({
                "status": "presented",
                "approval_id": approval["id"],
                **_opencode_presentation(
                    approval, args.session_id.strip(), args.call_id.strip()
                ),
            }))
        return 0
    if error != "No matching OpenCode permission presentation exists":
        _print_error(error or "Invalid OpenCode approval presentation", args)
        return 1

    approval_id = _resolve_approval_id(args.approval_id)
    session_id = args.session_id.strip()
    call_id = args.call_id.strip()
    token = args.token.strip()
    try:
        store = _import_approval_store()
        con = store._open_db()
        try:
            con.execute("BEGIN IMMEDIATE")
            approval = store.get_by_id(approval_id, con=con)
            if approval is None or approval.get("status") != "pending":
                raise ValueError(f"Approval {approval_id} is not pending")
            if approval.get("session_id") != session_id:
                raise ValueError("OpenCode presentation must come from the requesting session")
            shown = {
                "host": "opencode",
                "call_id": call_id,
                "token_sha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            }
            presenter = (getattr(args, "presenter_session_id", None) or "").strip()
            if presenter:
                shown["presenter_session_id"] = presenter
            store.record_event(
                approval_id,
                "SHOWN",
                agent_id="opencode-plugin",
                session_id=session_id,
                metadata_json=json.dumps(shown, sort_keys=True),
                con=con,
            )
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()
    except Exception as exc:
        _print_error(f"OpenCode presentation failed: {exc}", args)
        return 1
    if getattr(args, "json", False):
        print(json.dumps({
            "status": "presented",
            "approval_id": approval_id,
            **_opencode_presentation(
                approval, session_id, call_id, signature=getattr(args, "signature", None),
            ),
        }))
    return 0


def _import_consent_presentation():
    """Import the harness-neutral consent presentation renderer."""
    import sys as _sys

    hooks_dir = str(_PLUGIN_ROOT / "hooks")
    if hooks_dir not in _sys.path:
        _sys.path.insert(0, hooks_dir)
    from adapters import consent_presentation

    return consent_presentation


def _import_consent_events():
    """Import the harness-neutral consent vocabulary from the hooks package."""
    import sys as _sys

    hooks_dir = str(_PLUGIN_ROOT / "hooks")
    if hooks_dir not in _sys.path:
        _sys.path.insert(0, hooks_dir)
    from adapters import consent_events

    return consent_events


def cmd_opencode_decide(args) -> int:
    """Apply a native OpenCode permission reply to its bound Gaia approval.

    The reply is normalized into one neutral, correlated decision before any
    state moves: the lane a host delivered it on is carried as a neutral token,
    never as a host event name, and the correlation is a pure function of the
    approval and its binding so two deliveries of the same reply -- in
    different lanes or different processes -- collapse onto one identity.

    A ``once`` reply activates the single-use grant for this approval and a
    ``reject`` reply grants nothing; ``always`` is refused outright, because
    this protocol version issues no standing grant it could stand for.
    """
    approval, error = _opencode_binding(args, allow_approved=True)
    if error:
        _print_error(error, args)
        return 1
    try:
        consent = _import_consent_events()
        lane = getattr(args, "decision_lane", None) or consent.PREFERRED_DECISION_LANE
        consent.lane_rank(lane)
        binding = consent.binding_from_mapping(
            {
                "agent_id": approval.get("agent_id") or "opencode-plugin",
                "session_id": args.session_id,
                "call_id": args.call_id,
            }
        )
        decision = consent.build_decision(approval["id"], binding, args.reply)
    except Exception as exc:
        _print_error(f"OpenCode approval decision was not normalized: {exc}", args)
        return 1
    if decision.decision is consent.ConsentDecision.ALWAYS:
        try:
            store = _import_approval_store()
            store.record_event(
                approval["id"],
                "NOOP",
                agent_id=binding.agent_id,
                session_id=binding.session_id,
                metadata_json=json.dumps({
                    "reason": "always_refused",
                    "decision": decision.decision.value,
                    "decision_lane": lane,
                    "correlation_id": decision.correlation_id,
                    "agent_id": binding.agent_id,
                    "session_id": binding.session_id,
                    "call_id": binding.call_id,
                }, sort_keys=True),
            )
        except Exception as exc:
            _print_error(f"OpenCode refusal audit failed: {exc}", args)
            return 1
        _print_error(
            "OpenCode 'always' consent is unsupported: this protocol version issues "
            "only single-use grants, and a standing grant would have to be bounded and "
            "auditable before it could be honored. Reply 'once' per operation.",
            args,
        )
        return 1
    try:
        store = _import_approval_store()
        retry_descriptor = None
        if decision.decision is consent.ConsentDecision.REJECT:
            store.reject(approval["id"], args.session_id, agent_id="opencode-plugin")
            status = "rejected"
        else:
            activation = store.activate_approval_atomically(
                approval["id"],
                approver_session=args.session_id,
                agent_id=binding.agent_id,
                binding={
                    "agent_id": binding.agent_id,
                    "session_id": binding.session_id,
                    "call_id": binding.call_id,
                },
            )
            if not activation.success:
                raise ValueError(activation.reason)
            retry_descriptor = getattr(activation, "retry_descriptor", None)
            if not isinstance(retry_descriptor, dict):
                retry_descriptor = None
            status = "approved"
    except Exception as exc:
        _print_error(f"OpenCode approval decision failed: {exc}", args)
        return 1
    if getattr(args, "json", False):
        print(json.dumps({
            "status": status,
            "approval_id": approval["id"],
            "decision": decision.decision.value,
            "decision_lane": lane,
            "correlation_id": decision.correlation_id,
            "request_fingerprint": decision.request_fingerprint,
            "protocol_version": decision.protocol_version,
            "retry_descriptor": retry_descriptor,
        }))
    return 0


def cmd_history(args) -> int:
    """Show a temporal history of approvals across all sessions.

    Without a positional id, shows the most recent N approvals regardless
    of status (pending, approved, rejected, revoked). Use --limit to
    control how many rows to show.

    With a positional id, shows the event chain for that specific approval
    (delegates to cmd_history_single).

    Exits 0, or 1 when the query fails.
    """
    approval_id = getattr(args, "approval_id", None)
    if approval_id:
        return cmd_history_single(args)

    limit = getattr(args, "limit", 50)
    status_filter = getattr(args, "status", None)
    output_json = getattr(args, "json", False)

    try:
        store = _import_approval_store()
        rows = _with_reading(store.list_all(status=status_filter, limit=limit))
    except Exception as exc:
        _print_error(f"Failed to query history: {exc}", args)
        return 1

    if output_json:
        print(json.dumps(rows, indent=2, default=str))
        return 0

    display = _import_approval_display()
    display.print_history_table(rows)
    return 0


def cmd_run(args) -> int:
    """Run the next signed step of an approval as its requesting turn; exit with the step's own exit status."""
    from gaia.agent_identity import bound_caller, host_session_from_env
    from gaia.approvals import signed_step

    approval_id = _require_canonical_approval_id(args.approval_id, args)
    if approval_id is None:
        return 2
    turn = bound_caller()
    if not turn:
        _print_error("name the turn that requested the signature: --caller <turn id>, or main", args)
        return 2
    try:
        return signed_step.run(approval_id, session_id=host_session_from_env(), turn=turn)
    except signed_step.StepRefused as exc:
        _print_error(f"[GAIA_STEP_REFUSED] {exc}. Nothing ran.", args)
        return 2


def cmd_mcp_question(args) -> int:
    """Serve Gaia's signature question over MCP stdio until Codex closes the session."""
    import sys as _sys

    hooks_dir = str(_PLUGIN_ROOT / "hooks")
    if hooks_dir not in _sys.path:
        _sys.path.insert(0, hooks_dir)
    import codex_mcp

    return codex_mcp.main()


def cmd_replay(args) -> int:
    """Show the commands of an executed approval; it never runs them.

    Re-presents the sealed_payload of an approval after validating its
    fingerprint. With ``--dry-run`` or ``--json`` it prints and exits 0.
    Otherwise it prints, asks for confirmation (``--yes`` skips it), and then
    exits 1 with the instruction to create a new request-set, because replay
    does not execute shell text.

    Exits 1 as well when the approval is not found or has no EXECUTED payload.
    """
    raw_id = _require_canonical_approval_id(args.approval_id, args)
    if raw_id is None:
        return 1
    dry_run = getattr(args, "dry_run", False)
    skip_confirm = getattr(args, "yes", False)
    output_json = getattr(args, "json", False)

    try:
        store = _import_approval_store()
        approval = store.get_by_id(raw_id)
        if approval is None:
            _print_error(f"No approval found for id: {raw_id}", args)
            return 1
    except Exception as exc:
        _print_error(f"Failed to look up approval: {exc}", args)
        return 1

    # Retrieve and validate the payload.
    try:
        store = _import_approval_store()
        payload = store.get_executed_payload(raw_id)
    except Exception as exc:
        _print_error(f"Failed to retrieve payload: {exc}", args)
        return 1

    if payload is None:
        _print_error(
            f"No executed payload found for approval {raw_id}. "
            "Cannot replay an approval that was never executed.",
            args,
        )
        return 1

    # Validate fingerprint against REQUESTED event.
    try:
        from gaia.approvals.chain import verify_fingerprint
        import json as _json
        canon_json = _json.dumps(payload, sort_keys=True, separators=(",", ":"))
        store = _import_approval_store()
        con = store._open_db()
        try:
            verify_fingerprint(raw_id, canon_json, con)
        finally:
            con.close()
    except Exception as exc:
        _print_error(f"Replay fingerprint validation failed: {exc}", args)
        return 1

    commands = payload.get("commands") or []
    exact_content = payload.get("exact_content") or ""
    if not commands and exact_content:
        commands = [l.strip() for l in exact_content.splitlines() if l.strip()]

    if output_json:
        print(json.dumps({"approval_id": raw_id, "payload": payload, "commands": commands}))
        return 0

    print(f"\nReplay approval {raw_id}")
    print("-" * 60)
    op = payload.get("operation") or ""
    if op:
        print(f"  Operation : {op}")
    risk = payload.get("risk_level") or ""
    if risk:
        print(f"  Risk      : {risk}")
    if commands:
        print(f"  Commands  ({len(commands)}):")
        for i, cmd in enumerate(commands):
            print(f"    [{i}] {cmd}")
    else:
        print("  (No commands recorded)")

    if dry_run:
        print("\n[dry-run] -- commands not executed.")
        return 0

    if not skip_confirm:
        try:
            confirm = input("\nRe-execute these commands? [y/N] ").strip().lower()
        except EOFError:
            confirm = "n"
        if confirm not in ("y", "yes"):
            print("Replay cancelled.")
            return 0

    _print_error(
        "Replay does not execute shell text. Create a new request-set and issue "
        "each approved command as a separate Bash tool call in recorded order.",
        args,
    )
    return 1


def register(subparsers) -> None:
    """Register the 'approvals' subcommand group with the root parser."""
    p = subparsers.add_parser(
        "approvals",
        help="Manage T3 pending approvals",
        description="View, approve, reject, and replay Gaia approval requests.",
    )
    sub = p.add_subparsers(dest="approvals_cmd", metavar="SUBCOMMAND")
    sub.required = True

    p_list = sub.add_parser(
        "list",
        help="List pending approvals (legacy + DB)",
        description=(
            "List DB-backed command_set/semantic-signature grants, then the\n"
            "genuinely undecided pending approvals below them.\n\n"
            "The DB-grants table has three state columns, and they answer\n"
            "three different questions:\n"
            "  STATUS       -- the consent decision (approved/rejected/revoked/\n"
            "                  expired), read from the approvals table. A row only\n"
            "                  ever appears in this table after a decision was\n"
            "                  made, so STATUS is APPROVED here in practice.\n"
            "  GRANT_STATE  -- whether this already-approved grant's commands\n"
            "                  are still usable: PENDING (unconsumed, can still\n"
            "                  be replayed), CONSUMED, FAILED, REVOKED, EXPIRED.\n"
            "  OUTCOME      -- what became of the approved call: executed,\n"
            "                  failed, no_result, in_flight, unused, or\n"
            "                  legacy_executed/legacy_failed for old rows.\n\n"
            "The pending section's STATE is the undecided request's reading:\n"
            "pending, orphaned (no sign of life from its requester) or expired.\n"
            "GRANT_STATE=PENDING is never a decision awaiting your input --\n"
            "that only ever appears in the separate 'pending approval(s)'\n"
            "section beneath the DB-grants table, or via 'gaia approvals\n"
            "pending'. Use 'gaia approvals show APPROVAL_ID' for full detail."
        ),
    )
    p_list.add_argument("--json", action="store_true", help="JSON output")
    p_list.add_argument("--all-sessions", action="store_true", dest="all_sessions",
                        help="Include other sessions' approvals (default: this session's only)")
    p_list.add_argument("--include-stale", action="store_true", dest="include_stale",
                        help="Include orphaned and expired pending approvals (default: live only)")
    p_list.add_argument("--session", metavar="SESSION_ID", help="Filter by session ID")
    p_list.add_argument(
        "--orphans-only",
        action="store_true",
        dest="orphans_only",
        help="Show only the pendings whose STATE is orphaned",
    )
    p_list.set_defaults(func=cmd_list)

    p_pending = sub.add_parser(
        "pending",
        help="List pending approvals from the new approvals table",
        description=(
            "Show pending T3 approvals from the DB-backed approvals table.\n\n"
            "Default (no flags): this session's live pending approvals, including\n"
            "those its dispatched agents requested, plus a trailer counting what\n"
            "the scope hides.  A shell outside any host session sees every\n"
            "session's.\n\n"
            "--all-sessions adds other sessions' requests; --include-stale adds\n"
            "orphaned and expired ones; --session SESSION_ID scopes to that\n"
            "session instead."
        ),
    )
    p_pending.add_argument("--json", action="store_true", help="JSON output")
    p_pending.add_argument("--include-stale", action="store_true", dest="include_stale",
                           help="Include orphaned and expired requests (default: live only)")
    p_pending.add_argument(
        "--session",
        metavar="SESSION_ID",
        help=(
            "Filter to this exact session id.  Pass an orchestrator session id;\n"
            "do NOT rely on $CLAUDE_SESSION_ID inside a subagent -- it holds the\n"
            "subagent's own id, not the orchestrator's."
        ),
    )
    p_pending.add_argument(
        "--all-sessions",
        action="store_true",
        dest="all_sessions",
        help="Include other sessions' requests (default: this session's and its agents' only)",
    )
    p_pending.set_defaults(func=cmd_pending)

    p_show = sub.add_parser(
        "show",
        help="Show detail for a specific approval",
        description=(
            "Show full detail for an approval including its event chain.\n\n"
            "Requires the complete canonical approval_id and resolves it by\n"
            "exact equality. Short display labels and raw nonces are invalid."
        ),
    )
    p_show.add_argument(
        "approval_id", metavar="APPROVAL_ID",
        help="Full canonical approval_id P-<32 lowercase hex>",
    )
    show_output = p_show.add_mutually_exclusive_group()
    show_output.add_argument("--json", action="store_true", help="JSON detail output")
    show_output.add_argument(
        "--consent-surface",
        action="store_true",
        help=(
            "JSON signature surface: the text, the question object to ask "
            "(Approve / Reject / Details), its Details and the single strings both hosts ask"
        ),
    )
    p_show.set_defaults(func=cmd_show_v2)

    p_question = sub.add_parser(
        "question",
        help="Print the AskUserQuestion input that asks 1 to 4 pending signatures",
        description=(
            "Print, as JSON, the exact AskUserQuestion input for the given pending\n"
            "approvals, in the order given, with Approve / Reject / Details. In\n"
            "Claude Code each signature is one question listing its commands;\n"
            "in OpenCode each command is one question. Pass it unchanged: Gaia\n"
            "checks it and binds each answer.\n\n"
            "With no ids, in Claude Code, it asks every pending signature this\n"
            "session's specialists requested, oldest first, 4 per call, and says\n"
            "on stderr how many stay pending for the next call."
        ),
    )
    p_question.add_argument(
        "approval_ids", nargs="*", metavar="APPROVAL_ID",
        help="Full canonical approval_id P-<32 lowercase hex>, 0 to 4",
    )
    p_question.add_argument(
        "--details", action="store_true",
        help="Ask again so Gaia shows each signature's Details block (D29)",
    )
    p_question.set_defaults(func=cmd_question, json=True)

    p_revoke = sub.add_parser(
        "revoke",
        help="Revoke a pending approval",
        description=(
            "Revoke a pending approval from the new approvals table.\n\n"
            "Inserts a REVOKED event and updates status. For legacy\n"
            "command_set grants, falls back to the old revoke path."
        ),
    )
    p_revoke.add_argument(
        "approval_id",
        metavar="APPROVAL_ID",
        help="Full approval_id (P-{uuid4hex}) of the approval to revoke",
    )
    p_revoke.add_argument("--yes", action="store_true", help="Skip confirmation prompt")
    p_revoke.add_argument(
        "--reason", default=None,
        help="Why it is revoked; recorded on the REVOKED event of a pending approval",
    )
    p_revoke.set_defaults(func=cmd_revoke)

    p_approve = sub.add_parser(
        "approve",
        help="Approve a pending approval (cross-session)",
        description=(
            "Approve a pending T3 approval from any session.\n\n"
            "Inserts an APPROVED event and updates status to 'approved'.\n"
            "This is the cross-session path: session S2 can approve a\n"
            "pending approval created in session S1."
        ),
    )
    p_approve.add_argument(
        "approval_id",
        metavar="APPROVAL_ID",
        help="Full approval_id (P-{uuid4hex}) of the approval to approve",
    )
    p_approve.add_argument("--yes", action="store_true", help="Skip confirmation prompt")
    p_approve.add_argument("--json", action="store_true", help="JSON output")
    p_approve.set_defaults(func=cmd_approve)

    p_audit = sub.add_parser(
        "audit-secrets",
        help="Read-only: count stored approval text carrying a clear secret (values never printed)",
    )
    p_audit.add_argument("--db", help="Database file to scan (a copy); default: the live database")
    p_audit.add_argument("--emit-sql", action="store_true", help="Print the scrub transaction instead of the report")
    p_audit.add_argument("--json", action="store_true")
    p_audit.set_defaults(func=cmd_audit_secrets)

    p_request_set = sub.add_parser(
        "request-set",
        help=(
            "Create a governed plan-first COMMAND_SET request: the commands of one "
            "purpose; unrelated commands go in separate requests. Every phrase is "
            "written in the language the user writes in, explains the set as a whole, "
            "and is shown to the user verbatim; Gaia computes each command's effect"
        ),
    )
    p_request_set.add_argument(
        "--command", action="append", required=True,
        help=(
            "One step of the plan, in order: a single program (an interpreter with a "
            "script, -c or -e included) or a pipeline, whose highest stage decides its "
            "tier; never a chain, an interactive program, or an unquoted parenthesis -- "
            "quote it yourself, the signed bytes are the bytes that run. A T3 step is "
            "signed and runs only in its turn; any other step (a local git commit, a "
            "test) is shown in its position as unsigned and is neither asked nor "
            "reserved. At least one step must be T3. The content of a file a signed "
            "step runs or reads (a script, --*-file, -f) is sealed too: write the "
            "file before requesting, and a change before running needs a new signature. "
            "A signed step that succeeded needs a new signature to run again; one that "
            "never started, or failed where the failure proves nothing landed (a git push "
            "of one ref, one gh pr/issue/workflow/run call), may run again from the "
            "requesting turn until 30 minutes after the signature's window"
        ),
    )
    p_request_set.add_argument(
        "--what",
        help=(
            "Required: what the set does, in one human sentence (120 characters at most); "
            "the question shows it as Detail"
        ),
    )
    p_request_set.add_argument(
        "--question", help="Required: the short question the user answers (60 characters at most)"
    )
    p_request_set.add_argument(
        "--does", action="append",
        help=(
            "Optional: what each command does, once per --command (100 characters at most); "
            "the question shows Gaia's computed effect instead"
        ),
    )
    p_request_set.add_argument(
        "--impact", action="append",
        help="Optional: the impact of each command, once per --command (100 characters at most)",
    )
    p_request_set.add_argument(
        "--cwd", action="append",
        help="Directory each command runs in: once for all, or once per --command",
    )
    p_request_set.add_argument(
        "--expect-exit", action="append", dest="expect_exit", metavar="POSITION=CODES",
        help="Non-zero exits a command may end with and still advance the set, e.g. 2=1",
    )
    p_request_set.add_argument(
        "--rationale", help="Why the set is needed; shown in Details as Why",
    )
    p_request_set.add_argument(
        "--verification",
        help="Required: how the resulting state will be confirmed; shown in Details as How to check",
    )
    p_request_set.add_argument(
        "--shared-state", dest="shared_state",
        help=(
            "Required: what the set touches that others rely on (a shared branch, "
            "a cluster, a registry), or that it touches nothing shared, as a human "
            "sentence; shown in Details as What it touches"
        ),
    )
    p_request_set.add_argument(
        "--if-fails", dest="on_failure",
        help=(
            "What a failure midway leaves behind and how to recover; shown in Details "
            "as If it fails midway"
        ),
    )
    p_request_set.add_argument(
        "--rollback",
        help=(
            "Required: how the set is undone, or that it cannot be undone, as a human "
            "sentence, not a command; shown in Details as How to undo"
        ),
    )
    p_request_set.add_argument("--agent-id")
    p_request_set.add_argument("--session-id")
    p_request_set.add_argument("--json", action="store_true")
    p_request_set.set_defaults(func=cmd_request_set)

    p_request_file_write = sub.add_parser(
        "request-file-write",
        help=(
            "Proactively seal the phrases, rollback and verification for an "
            "upcoming protected-path Write/Edit"
        ),
    )
    p_request_file_write.add_argument("--path", required=True)
    p_request_file_write.add_argument(
        "--what",
        help="Required title: what the edit does, in one human sentence (120 characters at most)",
    )
    p_request_file_write.add_argument(
        "--question", help="Required: the short question the user answers (60 characters at most)"
    )
    p_request_file_write.add_argument(
        "--does", help="Required: what the edit does to the file (100 characters at most)"
    )
    p_request_file_write.add_argument(
        "--rationale", help="Why the edit is needed, in English; kept with the signature for review",
    )
    p_request_file_write.add_argument(
        "--verification",
        help="How the resulting state will be confirmed; sealed and shown verbatim",
    )
    p_request_file_write.add_argument(
        "--rollback",
        help=(
            "Required: how the edit is undone, or that it cannot be undone, as a human "
            "sentence in English, not a command; shown verbatim in Details"
        ),
    )
    p_request_file_write.add_argument(
        "--impact",
        help="Required: what changes for whoever runs it (100 characters at most)",
    )
    p_request_file_write.add_argument("--agent-id")
    p_request_file_write.add_argument("--session-id")
    p_request_file_write.add_argument("--json", action="store_true")
    p_request_file_write.set_defaults(func=cmd_request_file_write)

    for name, handler, help_text in (
        ("opencode-present", cmd_opencode_present, "Record an OpenCode approval presentation"),
        ("opencode-decide", cmd_opencode_decide, "Apply an OpenCode approval reply"),
    ):
        p_opencode = sub.add_parser(name, help=help_text)
        p_opencode.add_argument("approval_id", metavar="APPROVAL_ID")
        p_opencode.add_argument("--session-id", required=True)
        p_opencode.add_argument("--call-id", required=True)
        p_opencode.add_argument("--token", required=True)
        p_opencode.add_argument("--json", action="store_true", help="JSON output")
        if name == "opencode-present":
            p_opencode.add_argument(
                "--agent-id", required=True,
                help="The agent of the calling session; must be the approval's requester",
            )
            p_opencode.add_argument(
                "--presenter-session-id",
                help="The orchestrator session whose question shows it; recorded on SHOWN only",
            )
            p_opencode.add_argument(
                "--signature", metavar="LETTER",
                help="This approval's letter in a call asking several (D38 headers)",
            )
            p_opencode.add_argument(
                "--preview", action="store_true",
                help="Print the presentation after the same checks, recording no SHOWN",
            )
        if name == "opencode-decide":
            p_opencode.add_argument("--reply", choices=("once", "always", "reject"), required=True)
            # A neutral lane token, never a host event name: the harness edge
            # translates its own event spelling before it reaches this CLI.
            p_opencode.add_argument(
                "--decision-lane",
                choices=("preferred", "compatibility"),
                default="preferred",
            )
        p_opencode.set_defaults(func=handler)

    p_history = sub.add_parser(
        "history",
        help="Show temporal history of approvals or event chain for one approval",
        description=(
            "Without APPROVAL_ID: show the N most recent approvals across all\n"
            "sessions (any status). Use --limit to control how many.\n\n"
            "With APPROVAL_ID: show the full event chain for that approval."
        ),
    )
    p_history.add_argument(
        "approval_id",
        metavar="APPROVAL_ID",
        nargs="?",
        help="Optional P-{uuid4hex} to show events for one approval",
    )
    p_history.add_argument(
        "--limit",
        metavar="N",
        type=int,
        default=50,
        help="Maximum number of approvals to show (default: 50)",
    )
    p_history.add_argument(
        "--status",
        metavar="STATUS",
        default=None,
        help="Filter by status (pending, approved, rejected, revoked)",
    )
    p_history.add_argument("--json", action="store_true", help="JSON output")
    p_history.set_defaults(func=cmd_history)

    p_replay = sub.add_parser(
        "replay",
        help="Replay commands from an executed approval",
        description=(
            "Re-present and optionally re-execute the commands from an executed\n"
            "approval. Validates the fingerprint against the REQUESTED event before\n"
            "showing. Use --dry-run to print commands without executing."
        ),
    )
    p_replay.add_argument(
        "approval_id",
        metavar="APPROVAL_ID",
        help="P-{uuid4hex} of the approval to replay",
    )
    p_replay.add_argument("--dry-run", action="store_true", dest="dry_run", help="Preview only")
    p_replay.add_argument("--yes", action="store_true", help="Skip confirmation prompt")
    p_replay.add_argument("--json", action="store_true", help="JSON output")
    p_replay.set_defaults(func=cmd_replay)

    p_run = sub.add_parser(
        "run",
        help="Run the next signed step of an approval once, recording its real exit status",
        description=(
            "Run the next step APPROVAL_ID signs, as the turn that requested it: the sealed\n"
            "bytes, unchanged, in the folder they were sealed in. The step is spent before it\n"
            "runs and closed with the exit status its process returns, which this command\n"
            "exits with. A second run, another turn, or an approval not yet granted runs\n"
            "nothing and exits 2. On Codex every signed step runs this way, since Codex\n"
            "reports no exit status for a tool call."
        ),
    )
    p_run.add_argument("approval_id", metavar="APPROVAL_ID", help="P-{uuid4hex} of the granted approval")
    p_run.set_defaults(func=cmd_run)

    p_mcp = sub.add_parser(
        "mcp-question",
        help="Serve Gaia's signature question to Codex over MCP stdio (Codex starts it)",
        description=(
            "Gaia's MCP server for Codex: its one tool, signature, asks the user the pending\n"
            "request Gaia's PreToolUse recorded for that call, as a form with Approve and\n"
            "Reject only. Codex starts it from the installed folder's .codex/config.toml."
        ),
    )
    p_mcp.set_defaults(func=cmd_mcp_question)

    # reject
    p_reject = sub.add_parser(
        "reject",
        help="Reject a pending approval (or all with --all)",
        description=(
            "Reject a pending T3 approval.\n\n"
            "Single reject: provide the complete canonical APPROVAL_ID.\n"
            "Bulk reject:   use --all to reject every pending approval in one call.\n\n"
            "Bulk rejection is the user's and the orchestrator's. From a dispatched\n"
            "specialist both forms withdraw only what its own turn requested, and\n"
            "--all says how many requests it left and whose."
        ),
    )
    p_reject.add_argument(
        "approval_id",
        metavar="APPROVAL_ID",
        nargs="?",
        help="Full canonical approval_id P-<32 lowercase hex> (omit with --all)",
    )
    p_reject.add_argument(
        "--all",
        action="store_true",
        dest="all",
        help="Reject ALL pending approvals (ignores NONCE); a dispatched specialist's own turn's only",
    )
    p_reject.add_argument("--reason", metavar="REASON", help="Rejection reason applied to all rejected approvals")
    p_reject.add_argument("--json", action="store_true", help="JSON output")
    p_reject.set_defaults(func=cmd_reject)

    # reject-all
    p_reject_all = sub.add_parser(
        "reject-all",
        help="Reject all active pending approvals in one pass",
        description=(
            "Mark every active (non-expired, non-rejected) pending approval as rejected.\n\n"
            "Functionally equivalent to 'reject --all' but exposed as a first-class\n"
            "subcommand matching the pending-approvals skill's documented interface.\n\n"
            "Bulk rejection is the user's and the orchestrator's: from a dispatched\n"
            "specialist it rejects only what its own turn requested and says how\n"
            "many requests it left and whose.\n\n"
            "Use --dry-run to preview what would be rejected without writing changes.\n"
            "Use --workspace to operate on a different workspace's approval cache."
        ),
    )
    p_reject_all.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        help="Preview rejections without writing changes",
    )
    p_reject_all.add_argument(
        "--workspace",
        metavar="PATH",
        default=None,
        help="Operate on a different workspace's approval cache",
    )
    p_reject_all.set_defaults(func=cmd_reject_all)

    # clean
    p_clean = sub.add_parser("clean", help="Remove expired/stale approvals")
    p_clean.add_argument("--dry-run", action="store_true", dest="dry_run",
                         help="Show what would be removed without deleting")
    p_clean.add_argument("--json", action="store_true", help="JSON output")
    p_clean.set_defaults(func=cmd_clean)

    # stats
    p_stats = sub.add_parser("stats", help="Show approval system statistics")
    p_stats.add_argument("--json", action="store_true", help="JSON output")
    p_stats.set_defaults(func=cmd_stats)

    p.set_defaults(func=_approvals_default)


def cmd_approvals(args) -> int:
    """Top-level dispatcher for 'gaia approvals'.

    Called by bin/gaia which invokes cmd_{subcommand}(args). For grouped
    subcommands like approvals, this function delegates to the specific
    handler set via set_defaults(func=...) in register().
    """
    func = getattr(args, "func", None)
    if func is not None and func is not _approvals_default:
        return func(args)
    return _approvals_default(args)


def _approvals_default(args) -> int:
    """Default handler when no sub-subcommand is given."""
    print("Usage: gaia approvals SUBCOMMAND [options]")
    print("")
    print("  pending [--all-sessions]          -- list pending approvals (new DB)")
    print("  show APPROVAL_ID                  -- full detail with event chain")
    print("  approve APPROVAL_ID               -- cross-session approve")
    print("  revoke APPROVAL_ID                -- revoke a pending approval")
    print("  history [APPROVAL_ID] [--limit N] -- temporal history or per-approval chain")
    print("  replay APPROVAL_ID [--dry-run]    -- replay an executed approval")
    print("  list [--session S] [--orphans-only]  -- list (legacy + DB grants)")
    print("  reject APPROVAL_ID [--all]        -- reject exact canonical id")
    print("  reject-all [--dry-run]            -- bulk reject (legacy)")
    print("  clean [--dry-run]                 -- remove expired approvals")
    print("  stats                             -- approval system statistics")
    print("")
    print("Run 'gaia approvals --help' for more information.")
    return 0


def _build_standalone_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python bin/cli/approvals.py",
        description="Gaia approvals subcommand (standalone mode)",
    )
    subparsers = parser.add_subparsers(dest="approvals_cmd", metavar="SUBCOMMAND")
    subparsers.required = True

    p_list = subparsers.add_parser("list", help="List pending approvals")
    p_list.add_argument("--json", action="store_true")
    p_list.add_argument("--session", metavar="SESSION_ID")
    p_list.add_argument(
        "--orphans-only", action="store_true", dest="orphans_only",
        help="Show only the pendings whose STATE is orphaned",
    )
    p_list.set_defaults(func=cmd_list)

    p_pending = subparsers.add_parser("pending", help="List pending approvals (new DB)")
    p_pending.add_argument("--json", action="store_true")
    p_pending.add_argument("--session", metavar="SESSION_ID")
    p_pending.add_argument("--all-sessions", action="store_true", dest="all_sessions")
    p_pending.add_argument("--include-stale", action="store_true", dest="include_stale")
    p_pending.set_defaults(func=cmd_pending)

    p_show = subparsers.add_parser("show", help="Show approval detail")
    p_show.add_argument("approval_id", metavar="APPROVAL_ID")
    show_output = p_show.add_mutually_exclusive_group()
    show_output.add_argument("--json", action="store_true")
    show_output.add_argument("--consent-surface", action="store_true")
    p_show.set_defaults(func=cmd_show_v2)

    p_approve = subparsers.add_parser("approve", help="Approve a pending approval")
    p_approve.add_argument("approval_id", metavar="APPROVAL_ID")
    p_approve.add_argument("--yes", action="store_true")
    p_approve.add_argument("--json", action="store_true")
    p_approve.set_defaults(func=cmd_approve)

    p_revoke = subparsers.add_parser("revoke", help="Revoke a pending approval")
    p_revoke.add_argument("approval_id", metavar="APPROVAL_ID")
    p_revoke.add_argument("--yes", action="store_true")
    p_revoke.add_argument("--reason", default=None, help="Why it is revoked; recorded on the REVOKED event")
    p_revoke.set_defaults(func=cmd_revoke)

    p_history = subparsers.add_parser("history", help="Show approval history")
    p_history.add_argument("approval_id", metavar="APPROVAL_ID", nargs="?")
    p_history.add_argument("--limit", metavar="N", type=int, default=50)
    p_history.add_argument("--status", metavar="STATUS", default=None)
    p_history.add_argument("--json", action="store_true")
    p_history.set_defaults(func=cmd_history)

    p_replay = subparsers.add_parser("replay", help="Replay an executed approval")
    p_replay.add_argument("approval_id", metavar="APPROVAL_ID")
    p_replay.add_argument("--dry-run", action="store_true", dest="dry_run")
    p_replay.add_argument("--yes", action="store_true")
    p_replay.add_argument("--json", action="store_true")
    p_replay.set_defaults(func=cmd_replay)

    p_reject = subparsers.add_parser("reject", help="Reject a pending approval (or all with --all)")
    p_reject.add_argument("approval_id", metavar="APPROVAL_ID", nargs="?")
    p_reject.add_argument("--all", action="store_true", dest="all", help="Reject all pending approvals")
    p_reject.add_argument("--reason", metavar="REASON")
    p_reject.add_argument("--json", action="store_true")
    p_reject.set_defaults(func=cmd_reject)

    p_reject_all = subparsers.add_parser("reject-all", help="Reject all active pending approvals")
    p_reject_all.add_argument("--dry-run", action="store_true", dest="dry_run")
    p_reject_all.add_argument("--workspace", metavar="PATH", default=None)
    p_reject_all.set_defaults(func=cmd_reject_all)

    p_clean = subparsers.add_parser("clean", help="Remove expired approvals")
    p_clean.add_argument("--dry-run", action="store_true", dest="dry_run")
    p_clean.add_argument("--json", action="store_true")
    p_clean.set_defaults(func=cmd_clean)

    p_stats = subparsers.add_parser("stats", help="Approval system stats")
    p_stats.add_argument("--json", action="store_true")
    p_stats.set_defaults(func=cmd_stats)

    from gaia.cli_parsing import refuse_abbreviations

    return refuse_abbreviations(parser)


if __name__ == "__main__":
    parser = _build_standalone_parser()
    parsed = parser.parse_args()
    sys.exit(parsed.func(parsed))
