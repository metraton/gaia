"""Gaia's signature asked as an MCP elicitation form: recorded by the host's hook, settled by Gaia's MCP server.

The hook that judges the orchestrator's call to Gaia's question tool records which pending request it
asks (:func:`record_asked`); the server takes that record once (:func:`take_asked`), shows the request in
a form whose every field is a closed choice, and settles the answer through :func:`gaia.approvals.core.decide`
(:func:`settle`). An answer the hook did not record, or one carrying anything but a choice, decides nothing.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Optional

#: ``native_ref`` prefix of a presentation asked through an elicitation form.
NATIVE_PREFIX = "mcp-form:"
#: ``metadata_json.kind`` of the NOOP event recording that the server took a presentation.
TAKEN_KIND = "form_taken"
#: A recorded question older than this was not asked by the call that recorded it.
ASK_SECONDS = 120
DECISION_FIELD = "decision"
CHOICES = (("approve", "Approve: run it once"), ("reject", "Reject: run nothing"))


def form_schema() -> dict:
    """The form Gaia asks: one required choice between Approve and Reject, and nothing to type."""
    return {
        "type": "object",
        "properties": {DECISION_FIELD: {
            "type": "string", "title": "Decision",
            "enum": [key for key, _ in CHOICES], "enumNames": [label for _, label in CHOICES],
        }},
        "required": [DECISION_FIELD],
    }


def free_text_fields(schema: Mapping[str, Any]) -> list[str]:
    """The fields of *schema* a user could type into: any property that is not a closed string choice or a boolean."""
    properties = schema.get("properties") if isinstance(schema, Mapping) else None
    if not isinstance(properties, Mapping) or not properties:
        return ["(the form has no fields)"]
    open_fields = []
    for name, field in properties.items():
        if not isinstance(field, Mapping):
            open_fields.append(str(name))
        elif field.get("type") == "boolean":
            continue
        elif field.get("type") != "string" or not isinstance(field.get("enum"), list) or not field["enum"] \
                or not all(isinstance(choice, str) for choice in field["enum"]):
            open_fields.append(str(name))
    return open_fields


def native_ref(session_id: str, tool_use_id: str) -> str:
    return f"{NATIVE_PREFIX}{session_id}:{tool_use_id}"


def record_asked(approval_id: str, *, session_id: str, turn: str, tool_use_id: str) -> str:
    """Record that the call *tool_use_id* of *session_id* asks *approval_id*; raise ``SealError`` when it cannot be asked."""
    from gaia.approvals import core, store

    if not (session_id and tool_use_id):
        raise core.SealError("the host event carries no session or tool_use_id to bind the answer to")
    row = store.get_by_id(approval_id)
    if row is None or row.get("status") != "pending":
        raise core.SealError(f"{approval_id} is not a pending approval")
    core.check_presentable(json.loads(row.get("payload_json") or "{}"))
    ref = native_ref(session_id, tool_use_id)
    core.record_presentation(approval_id, native_ref=ref, session_id=session_id, agent_id=turn)
    return ref


def take_asked(approval_id: str) -> Optional[tuple[str, str]]:
    """``(native_ref, session_id)`` of the newest form question recorded for *approval_id* and not yet taken, taken now; else None."""
    from gaia.approvals import store
    from gaia.store.writer import _now_iso

    con = store._open_db()
    try:
        con.execute("BEGIN IMMEDIATE")
        rows = con.execute(
            "SELECT json_extract(metadata_json, '$.native_ref'), session_id, created_at FROM approval_events "
            "WHERE approval_id = ? AND event_type = 'SHOWN' AND json_extract(metadata_json, '$.native_ref') LIKE ? "
            "ORDER BY id DESC",
            (approval_id, NATIVE_PREFIX + "%"),
        ).fetchall()
        taken = {ref for (ref,) in con.execute(
            "SELECT json_extract(metadata_json, '$.native_ref') FROM approval_events WHERE approval_id = ? "
            "AND event_type = 'NOOP' AND json_extract(metadata_json, '$.kind') = ?", (approval_id, TAKEN_KIND),
        ).fetchall()}
        fresh = next((row for row in rows if row[0] not in taken and _within(row[2], _now_iso())), None)
        if fresh is None:
            con.rollback()
            return None
        store.record_event(
            approval_id, "NOOP", session_id=fresh[1],
            metadata_json=json.dumps({"kind": TAKEN_KIND, "native_ref": fresh[0]}, sort_keys=True), con=con,
        )
        con.commit()
        return fresh[0], fresh[1] or ""
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _within(recorded: Optional[str], now_iso: str) -> bool:
    from datetime import datetime

    try:
        start, end = (datetime.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S") for stamp in (recorded or "", now_iso))
    except ValueError:
        return False
    return 0 <= (end - start).total_seconds() <= ASK_SECONDS


def answer_choice(result: Mapping[str, Any]) -> Optional[str]:
    """The choice an elicitation result makes: ``approve`` or ``reject`` from an accepted form holding only that field, else None."""
    if not isinstance(result, Mapping) or result.get("action") != "accept":
        return None
    content = result.get("content")
    if not isinstance(content, Mapping) or set(content) != {DECISION_FIELD}:
        return None
    choice = content[DECISION_FIELD]
    return choice if choice in {key for key, _ in CHOICES} else None


def settle(ref: str, *, session_id: str, result: Mapping[str, Any]):
    """Apply one elicitation result to the request asked under *ref*; a dismissal or anything typed decides nothing."""
    from gaia.approvals.core import decide

    choice = answer_choice(result)
    free_text = None if choice else json.dumps(result.get("content") if isinstance(result, Mapping) else result)
    return decide(native_ref=ref, session_id=session_id, option_key=choice, free_text=free_text)


def message(approval_id: str) -> str:
    """The text the form shows: the request as Gaia renders it, with its Details."""
    from gaia.approvals import store, surface

    row = store.get_by_id(approval_id) or {}
    return surface.render(json.loads(row.get("payload_json") or "{}"), approval_id).details
