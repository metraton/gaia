"""One signed step run by Gaia itself, once, so its record carries the step's real exit status (D393)."""

from __future__ import annotations

import json
import ntpath
import os
import shlex
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

TERMINAL_EVENT = "gaia approvals run"
_NOT_INHERITED = ("GAIA_STORE_ENTRY_POINT", "BASH_ENV", "ENV")
RUN_TAKEN = "run_taken"
ADMIT_SECONDS = 120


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


def _quoted(text: str, *, windows: bool) -> str:
    return "'" + text.replace("'", "''") + "'" if windows else shlex.quote(text)


def run_line(approval_id: str, turn: str) -> Optional[str]:
    """The exact command the requesting *turn* runs to execute the step *approval_id* signs, or None without a recorded Python.

    It names the Python ``gaia install`` recorded (``GAIA_PYTHON``, exported by the Codex launcher) and this package's
    ``bin/gaia`` by absolute path, since the line runs outside the sandbox and PATH may name a folder the sandbox writes.
    """
    python = os.environ.get("GAIA_PYTHON") or ""
    windows = sys.platform == "win32"
    if not (ntpath.isabs(python) if windows else os.path.isabs(python)):
        return None
    gaia = str(Path(os.path.abspath(__file__)).parents[2] / "bin" / "gaia")
    call = "& " if windows else ""
    return (f"{call}{_quoted(python, windows=windows)} -I {_quoted(gaia, windows=windows)} "
            f"approvals run {approval_id} --caller {turn}")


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


def admit(approval_id: str, *, turn: str, session_id: str, tool_use_id: str) -> None:
    """Record that the host's PreToolUse let *turn*'s exact run line for *approval_id* through, as call *tool_use_id*."""
    from gaia.approvals import store
    from gaia.approvals.chain import RUN_ADMITTED

    if not (turn and session_id and tool_use_id):
        raise StepRefused("the host event names no turn, session or call to admit the run line for")
    store.record_event(approval_id, "NOOP", session_id=session_id, agent_id=turn, metadata_json=json.dumps(
        {"kind": RUN_ADMITTED, "turn": turn, "tool_use_id": tool_use_id}, sort_keys=True))


def _take_admission(approval_id: str, *, turn: str, session_id: str) -> None:
    """Take the newest admission the host recorded for *turn* in *session_id*, or raise :class:`StepRefused`."""
    from gaia.approvals import store
    from gaia.approvals.chain import RUN_ADMITTED
    from gaia.approvals.form_question import _within
    from gaia.store.writer import _now_iso

    con = store._open_db()
    try:
        con.execute("BEGIN IMMEDIATE")
        admitted = con.execute(
            "SELECT id, json_extract(metadata_json, '$.tool_use_id'), created_at FROM approval_events "
            "WHERE approval_id = ? AND event_type = 'NOOP' AND json_extract(metadata_json, '$.kind') = ? "
            "AND json_extract(metadata_json, '$.turn') = ? AND session_id = ? ORDER BY id DESC",
            (approval_id, RUN_ADMITTED, turn, session_id),
        ).fetchall()
        taken = {row_id for (row_id,) in con.execute(
            "SELECT json_extract(metadata_json, '$.admission') FROM approval_events WHERE approval_id = ? "
            "AND event_type = 'NOOP' AND json_extract(metadata_json, '$.kind') = ?", (approval_id, RUN_TAKEN),
        ).fetchall()}
        fresh = next((row for row in admitted if row[0] not in taken
                      and _within(row[2], _now_iso(), ADMIT_SECONDS)), None)
        if fresh is None:
            con.rollback()
            raise StepRefused(
                f"no host event admitted this run of {approval_id} for {turn}: a step runs only as the run line "
                "its requester sends as its own tool call"
            )
        store.record_event(approval_id, "NOOP", session_id=session_id, agent_id=turn, metadata_json=json.dumps(
            {"kind": RUN_TAKEN, "admission": fresh[0], "tool_use_id": fresh[1]}, sort_keys=True), con=con)
        con.commit()
    except StepRefused:
        raise
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def claim(approval_id: str, *, session_id: str, turn: str) -> Claim:
    """Spend the next step of *approval_id* for *turn*, or raise :class:`StepRefused` with nothing spent."""
    from gaia.approvals.core import match_command
    from gaia.approvals.host_sandbox import SandboxRefused, refuse_inside_sandbox
    from gaia.store.writer import consume_db_semantic_grant

    try:
        refuse_inside_sandbox(f"running the step {approval_id} signs")
    except SandboxRefused as exc:
        raise StepRefused(f"{exc}. Send the run line with escalation (sandbox_permissions "
                          "\"require_escalated\"), as its own tool call; Gaia lets only that line leave") from None
    _requested(approval_id, turn)
    grant = _grant(approval_id)
    if grant is None:
        raise StepRefused(f"{approval_id} carries no grant to run")
    if session_id and grant["session_id"] != session_id:
        raise StepRefused(f"{approval_id} was signed for the session {grant['session_id']}, not {session_id}")
    _take_admission(approval_id, turn=turn, session_id=grant["session_id"] or "")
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
    """The shell at a fixed system path, never one found on PATH, with no startup file of its own."""
    if sys.platform == "win32":
        root = os.environ.get("SystemRoot") or r"C:\Windows"
        shell = ntpath.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        return [shell, "-NoProfile", "-NonInteractive", "-Command", command]
    if os.path.isfile("/bin/bash"):
        return ["/bin/bash", "--noprofile", "--norc", "-c", command]
    return ["/bin/sh", "-c", command]


def run(approval_id: str, *, session_id: str, turn: str) -> int:
    """Claim the step, run its sealed bytes once in its sealed folder, record the real exit status and return it."""
    from gaia.approvals.core import close_call

    step = claim(approval_id, session_id=session_id, turn=turn)
    env = {key: value for key, value in os.environ.items() if key not in _NOT_INHERITED}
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
