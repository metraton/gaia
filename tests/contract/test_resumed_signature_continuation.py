"""A specialist resumed after a signature it requested writes and closes a live continuation row (birth on resume -> continuation -> finalize -> stop gate)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_REPO_ROOT / "hooks"), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters.claude_code import ClaudeCodeAdapter  # noqa: E402
from gaia.store.writer import (  # noqa: E402
    insert_dispatched_handoff,
    stamp_harness_agent_id,
)
from tests.fixtures.agent_ids import valid_agent_id  # noqa: E402

CONTRACT_CLI = _REPO_ROOT / "bin" / "cli" / "contract.py"

WORKSPACE = "me"
AGENT_NAME = "gaia-system"
AGENT_ID = valid_agent_id("resumed-signature")
HARNESS_ID = valid_agent_id("resumed-signature-harness")
SESSION_ID = "sess-resumed-signature"
APPROVAL_ID = "P-0123456789abcdef0123456789abcdef"
FIRST_CONTRACT = f"{AGENT_ID}.requested"


@pytest.fixture()
def env(tmp_path, monkeypatch) -> dict:
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia_data"))
    monkeypatch.setenv("GAIA_WORKSPACE", WORKSPACE)
    for var in (
        "GAIA_DB", "GAIA_DB_PATH", "CLAUDE_SESSION_ID", "GAIA_DISPATCH_AGENT",
        "GAIA_CONTRACT_FULL_VERDICT_GATE", "GAIA_CONTRACT_MAX_REJECTIONS",
    ):
        monkeypatch.delenv(var, raising=False)
    return dict(os.environ)


@pytest.fixture()
def db(env) -> Path:
    return Path(env["GAIA_DATA_DIR"]) / "gaia.db"


def _cli(env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CONTRACT_CLI), *args],
        capture_output=True, text=True, env=env, timeout=60,
    )


def _ok(result: subprocess.CompletedProcess) -> None:
    assert result.returncode == 0, result.stderr or result.stdout


def _request_approval(db: Path) -> None:
    con = sqlite3.connect(str(db))
    try:
        con.execute(
            "INSERT INTO approvals (id, agent_id, session_id, status, fingerprint, payload_json) "
            "VALUES (?, ?, ?, 'pending', 'fp', '{}')",
            (APPROVAL_ID, AGENT_NAME, SESSION_ID),
        )
        con.commit()
    finally:
        con.close()


def _grant_approval(db: Path) -> None:
    con = sqlite3.connect(str(db))
    try:
        con.execute(
            "INSERT INTO approval_events (approval_id, event_type, agent_id, session_id) "
            "VALUES (?, 'APPROVED', ?, ?)",
            (APPROVAL_ID, AGENT_NAME, SESSION_ID),
        )
        con.execute("UPDATE approvals SET status = 'approved' WHERE id = ?", (APPROVAL_ID,))
        con.commit()
    finally:
        con.close()


def _row(db: Path, contract_id: str) -> dict:
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            "SELECT * FROM agent_contract_handoffs WHERE contract_id = ?", (contract_id,),
        ).fetchone()
        return dict(row) if row else {}
    finally:
        con.close()


def _handback_transcript(path: Path) -> str:
    entries = [
        {"type": "assistant", "timestamp": "2026-12-01T00:00:01Z", "message": {
            "role": "assistant", "stop_reason": "tool_use",
            "content": [{"type": "tool_use", "id": "toolu_handback", "name": "SubagentHandback",
                         "input": {"message": "closed"}}],
        }},
        {"type": "user", "timestamp": "2026-12-01T00:00:02Z", "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "toolu_handback", "content": "ok"}],
        }},
    ]
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return str(path)


def _token_cut_transcript(path: Path) -> str:
    entry = {"type": "assistant", "timestamp": "2026-12-01T00:00:01Z", "message": {
        "role": "assistant", "stop_reason": "max_tokens", "content": [{"type": "text", "text": "Cl"}],
    }}
    path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    return str(path)


def _stop(tmp_path: Path, transcript=_handback_transcript) -> "tuple[int, dict]":
    adapter = ClaudeCodeAdapter()
    payload = {
        "hook_event_name": "SubagentStop",
        "session_id": SESSION_ID,
        "agent_type": AGENT_NAME,
        "agent_id": HARNESS_ID,
        "agent_transcript_path": transcript(tmp_path / "agent.jsonl"),
        "last_assistant_message": "closed",
        "cwd": str(tmp_path),
    }
    response = adapter.adapt_subagent_stop(adapter.parse_event(json.dumps(payload)))
    return response.exit_code, response.output


def _resume_start() -> str:
    result = ClaudeCodeAdapter().adapt_subagent_start({
        "hook_event_name": "SubagentStart",
        "session_id": SESSION_ID,
        "agent_type": AGENT_NAME,
        "agent_id": HARNESS_ID,
    })
    return result.additional_context or ""


def _send_resume(message: str) -> dict:
    adapter = ClaudeCodeAdapter()
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": SESSION_ID,
        "tool_name": "SendMessage",
        "tool_input": {"to": HARNESS_ID, "summary": "Approved", "message": message},
    }
    return adapter.adapt_pre_tool_use(adapter.parse_event(json.dumps(payload))).output


def _contract_id_named_in(context: str) -> str:
    for line in context.splitlines():
        if line.startswith("contract_id: "):
            return line.split(":", 1)[1].strip()
    return ""


def _request_signature(env: dict, db: Path, tmp_path: Path) -> None:
    insert_dispatched_handoff(
        contract_id=FIRST_CONTRACT, agent_id=AGENT_ID, workspace=WORKSPACE,
        session_id=SESSION_ID, kind="investigation", agent_name=AGENT_NAME,
        dispatch_prompt_id="prompt-1", db_path=db,
    )
    stamp_harness_agent_id(FIRST_CONTRACT, HARNESS_ID, db_path=db)
    _request_approval(db)
    _ok(_cli(env, "fill", "--draft-id", FIRST_CONTRACT, "--json", json.dumps({
        "approval_request": {
            "approval_id": APPROVAL_ID,
            "operation": "push the release branch",
            "exact_content": "git -C /repo push origin main",
            "scope": "origin/main",
            "risk_level": "medium",
            "rollback": "revert the merge",
            "verification": "git ls-remote shows the new tip",
        },
        "conclusion": f"APPROVAL_REQUEST {APPROVAL_ID}: push the release branch.",
    })))
    _ok(_cli(env, "set", "--draft-id", FIRST_CONTRACT, "agent_status.agent_state", "APPROVAL_REQUEST"))
    _ok(_cli(env, "finalize", "--draft-id", FIRST_CONTRACT))
    exit_code, output = _stop(tmp_path)
    assert exit_code == 0, output


def test_a_handback_close_keeps_the_requested_approval_on_its_clean_row(env, db, tmp_path):
    _request_signature(env, db, tmp_path)

    row = _row(db, FIRST_CONTRACT)
    assert row["agent_state"] == "APPROVAL_REQUEST"
    assert row["cut_reason"] is None, (
        "a turn that handed back after its own finalize is a clean close; the stop "
        "must not re-converge it as a salvaged truncation"
    )
    envelope = json.loads(row["raw_handoff_json"])
    assert envelope["approval_request"]["approval_id"] == APPROVAL_ID
    assert "salvaged" not in envelope


def test_a_token_cut_after_the_agents_own_finalize_does_not_mark_its_row_cut(env, db, tmp_path):
    _request_signature(env, db, tmp_path)

    exit_code, output = _stop(tmp_path, transcript=_token_cut_transcript)

    assert exit_code == 0, output
    assert output.get("stop_reason_classification") == "truncation"
    assert _row(db, FIRST_CONTRACT)["cut_reason"] is None


def test_the_resumed_turn_is_born_into_a_live_continuation_it_writes_and_closes(env, db, tmp_path):
    _request_signature(env, db, tmp_path)
    _grant_approval(db)

    context = _resume_start()
    live = _contract_id_named_in(context)
    assert live and live != FIRST_CONTRACT, (
        f"the resumed start must name a live contract of its own; it injected {context!r}"
    )
    assert FIRST_CONTRACT in context
    link = _row(db, live)
    assert link["agent_state"] == "DISPATCHED"
    assert link["continues_handoff_id"] == _row(db, FIRST_CONTRACT)["id"]
    assert link["harness_agent_id"] == HARNESS_ID

    _ok(_cli(env, "fill", "--draft-id", live, "--json", json.dumps({
        "agent_status": {"next_action": "done"},
        "evidence_report": {
            "key_outputs": [f"ran {APPROVAL_ID} index 1, exit 0"],
            "verification": {"type": "none", "result": "pass", "details": "pushed"},
        },
        "conclusion": "COMPLETE. Ran the signed push; the remote shows the new tip.",
    })))
    _ok(_cli(env, "set", "--draft-id", live, "agent_status.agent_state", "COMPLETE"))
    _ok(_cli(env, "finalize", "--draft-id", live))

    exit_code, output = _stop(tmp_path)

    assert exit_code == 0, output.get("contract_rejection_reason") or output
    assert output.get("contract_gate_source") == "row"
    closed_link = _row(db, live)
    assert closed_link["agent_state"] == "COMPLETE" and closed_link["cut_reason"] is None
    assert "ran " + APPROVAL_ID in closed_link["raw_handoff_json"]
    first = _row(db, FIRST_CONTRACT)
    assert first["agent_state"] == "APPROVAL_REQUEST" and first["cut_reason"] is None
    assert json.loads(first["raw_handoff_json"])["approval_request"]["approval_id"] == APPROVAL_ID


def test_the_resume_message_names_the_live_continuation_the_agent_writes(env, db, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _request_signature(env, db, tmp_path)
    _grant_approval(db)
    message = f"Approval {APPROVAL_ID} is approved. Run it now."

    specific = _send_resume(message).get("hookSpecificOutput", {})

    assert specific.get("permissionDecision") == "allow", specific
    updated = specific.get("updatedInput") or {}
    assert updated.get("to") == HARNESS_ID and updated.get("summary") == "Approved"
    assert updated.get("message", "").startswith(message)
    live = _contract_id_named_in(updated["message"])
    assert live and live != FIRST_CONTRACT, (
        "SubagentStart context never reaches a SendMessage resume, so the message "
        f"itself must name the live contract; it reads {updated.get('message')!r}"
    )
    assert FIRST_CONTRACT in updated["message"]
    assert _row(db, live)["continues_handoff_id"] == _row(db, FIRST_CONTRACT)["id"]

    restarted = _resume_start()
    assert _contract_id_named_in(restarted) == live and FIRST_CONTRACT in restarted


def test_a_message_to_a_turn_still_open_is_left_as_written(env, db, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    insert_dispatched_handoff(
        contract_id=FIRST_CONTRACT, agent_id=AGENT_ID, workspace=WORKSPACE,
        session_id=SESSION_ID, kind="investigation", agent_name=AGENT_NAME,
        dispatch_prompt_id="prompt-1", db_path=db,
    )
    stamp_harness_agent_id(FIRST_CONTRACT, HARNESS_ID, db_path=db)

    assert _send_resume("Heads-up: the base branch moved.") == {}


def test_a_write_addressed_to_the_closed_contract_lands_on_the_live_one_and_says_so(env, db, tmp_path):
    _request_signature(env, db, tmp_path)
    _grant_approval(db)
    live = _contract_id_named_in(_resume_start())

    wrote = _cli(env, "fill", "--draft-id", FIRST_CONTRACT, "--json", json.dumps({
        "agent_status": {"next_action": "done"},
        "evidence_report": {
            "key_outputs": [f"ran {APPROVAL_ID} index 1, exit 0"],
            "verification": {"type": "none", "result": "pass", "details": "pushed"},
        },
        "conclusion": "COMPLETE. Ran the signed push; the remote shows the new tip.",
    }))
    _ok(wrote)
    assert live in wrote.stderr and FIRST_CONTRACT in wrote.stderr, wrote.stderr
    _ok(_cli(env, "set", "--draft-id", FIRST_CONTRACT, "agent_status.agent_state", "COMPLETE"))
    closed = _cli(env, "finalize", "--draft-id", FIRST_CONTRACT)
    _ok(closed)
    assert live in closed.stderr, closed.stderr

    assert _row(db, live)["agent_state"] == "COMPLETE"
    assert "ran " + APPROVAL_ID in _row(db, live)["raw_handoff_json"]
    first = _row(db, FIRST_CONTRACT)
    assert first["agent_state"] == "APPROVAL_REQUEST"
    assert "ran " + APPROVAL_ID not in first["raw_handoff_json"]
    exit_code, output = _stop(tmp_path)
    assert exit_code == 0, output.get("contract_rejection_reason") or output


def test_a_resumed_turn_that_records_nothing_is_still_rejected(env, db, tmp_path):
    _request_signature(env, db, tmp_path)
    _grant_approval(db)
    live = _contract_id_named_in(_resume_start())

    exit_code, output = _stop(tmp_path)

    assert exit_code == 2, output
    assert output.get("contract_gate_source") == "row_unfinalized"
    assert live and live in json.dumps(output), (
        "the rejection must send the turn to its own live contract, not the closed one"
    )
    assert _row(db, FIRST_CONTRACT)["cut_reason"] is None
