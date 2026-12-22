"""One signed step run by Gaia itself, so its record carries the step's real exit status (D393).

A host whose terminal event reports no exit status (Codex 0.178.0) never runs a signed step from the
model's retry: the requesting turn runs ``gaia approvals run <id> --caller <turn>``, which claims the
grant through the approvals core, runs the sealed bytes unchanged in the sealed folder, and closes the
step with the exit status the process returned.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from typing import Optional

#: ``terminal_event`` of the EXECUTED or FAILED event a step run here records.
TERMINAL_EVENT = "gaia approvals run"
#: The variable that marks a process as one of Gaia's store entry points; the signed bytes do not inherit it.
_ENTRY_POINT_ENV = "GAIA_STORE_ENTRY_POINT"


class StepRefused(ValueError):
    """The step was not claimed, so nothing ran and nothing was spent."""


@dataclass(frozen=True)
class Claim:
    """A claimed step: the sealed bytes and folder, and the correlation its close settles against."""

    approval_id: str
    command: str
    cwd: str
    session_id: str
    tool_use_id: str
    reserved: bool


def run_line(approval_id: str, turn: str) -> str:
    """The exact command the requesting *turn* runs to execute the step *approval_id* signs."""
    return f"gaia approvals run {approval_id} --caller {turn}"


def _grant(approval_id: str) -> Optional[dict]:
    from gaia.approvals.store import _open_db

    con = _open_db()
    try:
        row = con.execute(
            "SELECT scope, status, session_id, agent_id, command_set_json, next_index, expires_at "
            "FROM approval_grants WHERE approval_id = ?", (approval_id,),
        ).fetchone()
    finally:
        con.close()
    keys = ("scope", "status", "session_id", "agent_id", "command_set_json", "next_index", "expires_at")
    return dict(zip(keys, row)) if row else None


def live_grant(approval_id: str, *, turn: str) -> bool:
    """Whether *approval_id* holds a step *turn* requested that has not been run yet."""
    try:
        _requested(approval_id, turn)
    except StepRefused:
        return False
    grant = _grant(approval_id)
    if grant is None:
        return False
    if grant["scope"] == "COMMAND_SET":
        return grant["status"] == "PENDING" and int(grant["next_index"] or 0) < len(
            json.loads(grant["command_set_json"] or "[]"))
    return grant["scope"] == "SCOPE_SEMANTIC_SIGNATURE" and grant["status"] == "PENDING" and not _expired(grant)


def _expired(grant: dict) -> bool:
    from gaia.store.writer import _now_iso

    return bool(grant.get("expires_at")) and grant["expires_at"] <= _now_iso()


def _requested(approval_id: str, turn: str) -> dict:
    from gaia.approvals import store

    row = store.get_by_id(approval_id)
    if row is None:
        raise StepRefused(f"{approval_id} is no approval Gaia holds")
    try:
        payload = json.loads(row.get("payload_json") or "{}")
    except (TypeError, ValueError):
        payload = {}
    requested = str(payload.get("requested_turn") or "")
    if requested != turn:
        raise StepRefused(
            f"{approval_id} was requested by the turn {requested or '(none)'}, and this shell runs {turn}: "
            "a signature is spent only by the turn that asked for it"
        )
    if row.get("status") != "approved":
        raise StepRefused(f"{approval_id} is {row.get('status') or 'unknown'}, not approved")
    return row


def claim(approval_id: str, *, session_id: str, turn: str) -> Claim:
    """Spend the next step of *approval_id* for *turn*, or raise :class:`StepRefused` with nothing spent."""
    from gaia.approvals.core import match_command
    from gaia.store.writer import consume_db_semantic_grant

    _requested(approval_id, turn)
    grant = _grant(approval_id)
    if grant is None:
        raise StepRefused(f"{approval_id} carries no grant to run")
    if session_id and grant["session_id"] != session_id:
        raise StepRefused(f"{approval_id} was signed for the session {grant['session_id']}, not {session_id}")
    sealed = json.loads(grant["command_set_json"] or "[]")
    if grant["scope"] == "COMMAND_SET":
        index = int(grant["next_index"] or 0)
        if grant["status"] != "PENDING" or index >= len(sealed):
            raise StepRefused(f"every step {approval_id} signs has run")
        item = sealed[index]
        tool_use_id = f"gaia-run-{uuid.uuid4().hex}"
        reserved = match_command(
            item["command"], cwd=item["cwd"], session_id=grant["session_id"], agent_id=grant["agent_id"],
            tool_use_id=tool_use_id, turn=turn,
        )
        if reserved is None or reserved["approval_id"] != approval_id:
            raise StepRefused(f"step [{index}] of {approval_id} cannot be reserved now; nothing ran")
        return Claim(approval_id, item["command"], item["cwd"], grant["session_id"], tool_use_id, True)
    if grant["scope"] != "SCOPE_SEMANTIC_SIGNATURE":
        raise StepRefused(f"{approval_id} signs no command")
    if grant["status"] != "PENDING":
        raise StepRefused(f"the command {approval_id} signs has already run")
    if _expired(grant):
        raise StepRefused(f"the window of {approval_id} has closed")
    if not consume_db_semantic_grant(approval_id):
        raise StepRefused(f"the command {approval_id} signs has already run")
    return Claim(approval_id, sealed["command"], sealed.get("cwd") or os.getcwd(), grant["session_id"] or "",
                 f"gaia-run-{uuid.uuid4().hex}", False)


def _argv(command: str) -> list:
    if sys.platform == "win32":
        return ["powershell", "-NoProfile", "-Command", command]
    return [shutil.which("bash") or "/bin/sh", "-c", command]


def run(approval_id: str, *, session_id: str, turn: str) -> int:
    """Claim the step, run its sealed bytes once in its sealed folder, record the real exit status and return it."""
    from gaia.approvals.core import close_call

    step = claim(approval_id, session_id=session_id, turn=turn)
    env = {key: value for key, value in os.environ.items() if key != _ENTRY_POINT_ENV}
    error = ""
    try:
        exit_code = subprocess.run(_argv(step.command), cwd=step.cwd, env=env, check=False).returncode
    except OSError as exc:
        exit_code, error = 127, str(exc)
    close_call(
        approval_id, command=step.command, session_id=step.session_id, tool_use_id=step.tool_use_id,
        exit_code=exit_code, reserved=step.reserved, terminal_event=TERMINAL_EVENT, error=error,
    )
    return exit_code
