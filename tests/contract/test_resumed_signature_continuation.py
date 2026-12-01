"""The work a specialist does after a resumed signature lands on a contract row.

Measured in session fb71a6e8 (handoffs 41654, 41685, 41721, 41751, 41776): a
specialist closes APPROVAL_REQUEST, the user signs, the orchestrator resumes it,
it runs the command and hands back -- and the execution exists only in the
message. Three links produced that, and each test below fails on one of them:

  * Every Claude Code turn now ends with the SubagentHandback tool, so the last
    stop reason in the transcript is ``tool_use``, which was read as a host cut.
    The gate then never rejected, and the truncation salvage re-converged the
    cleanly finalized APPROVAL_REQUEST row into a degraded cut row.
  * The resumed SubagentStart injected nothing, so the resumed turn had no live
    contract named to it; only an agent that happened to write to its old id got
    a continuation.
  * With no live contract, the stop gate resolved the old row again.

Driven through the real adapter, the real store writers and the real contract
CLI (a subprocess against the standalone shim) with an isolated GAIA_DATA_DIR.
"""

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
    """A turn that ended the way every Claude Code specialist ends now: a SubagentHandback call."""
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


def _contract_id_named_in(context: str) -> str:
    for line in context.splitlines():
        if line.startswith("contract_id: "):
            return line.split(":", 1)[1].strip()
    return ""


def _request_signature(env: dict, db: Path, tmp_path: Path) -> None:
    """Turn one: born at dispatch, finalized APPROVAL_REQUEST, stopped by a hand-back."""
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
