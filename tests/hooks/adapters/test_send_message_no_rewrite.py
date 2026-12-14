"""A SendMessage resume runs as the orchestrator wrote it; the resumed agent's first tool call carries its contract."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
for _p in (str(_REPO_ROOT / "hooks"), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters.claude_code import ClaudeCodeAdapter  # noqa: E402
from gaia.store.writer import insert_dispatched_handoff, stamp_harness_agent_id  # noqa: E402
from tests.fixtures.agent_ids import valid_agent_id  # noqa: E402

WORKSPACE = "me"
AGENT_NAME = "gaia-system"
AGENT_ID = valid_agent_id("send-message-no-rewrite")
HARNESS_ID = valid_agent_id("send-message-no-rewrite-harness")
SESSION_ID = "sess-send-message-no-rewrite"
FIRST_CONTRACT = f"{AGENT_ID}.first"
RESUMED_HEADING = "# Your Contract (resumed)"


@pytest.fixture()
def db(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia_data"))
    monkeypatch.setenv("GAIA_WORKSPACE", WORKSPACE)
    for var in ("GAIA_DB", "GAIA_DB_PATH", "CLAUDE_SESSION_ID", "GAIA_DISPATCH_AGENT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(ClaudeCodeAdapter, "RESUME_MAP_CACHE_DIR", tmp_path / "resume-map")
    monkeypatch.chdir(tmp_path)
    db_path = tmp_path / "gaia_data" / "gaia.db"
    insert_dispatched_handoff(
        contract_id=FIRST_CONTRACT, agent_id=AGENT_ID, workspace=WORKSPACE,
        session_id=SESSION_ID, kind="investigation", agent_name=AGENT_NAME,
        dispatch_prompt_id="prompt-1", db_path=db_path,
    )
    stamp_harness_agent_id(FIRST_CONTRACT, HARNESS_ID, db_path=db_path)
    return db_path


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


def _close(db: Path, contract_id: str) -> None:
    con = sqlite3.connect(str(db))
    try:
        con.execute(
            "UPDATE agent_contract_handoffs SET agent_state = 'APPROVAL_REQUEST' WHERE contract_id = ?",
            (contract_id,),
        )
        con.commit()
    finally:
        con.close()


def _pre_tool_use(payload: dict) -> dict:
    adapter = ClaudeCodeAdapter()
    event = {"hook_event_name": "PreToolUse", "session_id": SESSION_ID, **payload}
    response = adapter.adapt_pre_tool_use(adapter.parse_event(json.dumps(event)))
    assert response.exit_code == 0, response.output
    return response.output


def _send_resume(message: str) -> dict:
    return _pre_tool_use({
        "tool_name": "SendMessage",
        "tool_input": {"to": HARNESS_ID, "summary": "Approved", "message": message},
    })


def _resumed_call_context(tmp_path: Path) -> str:
    target = tmp_path / "notes.txt"
    target.write_text("x", encoding="utf-8")
    output = _pre_tool_use({
        "tool_name": "Read",
        "tool_input": {"file_path": str(target)},
        "agent_id": HARNESS_ID,
        "agent_type": AGENT_NAME,
    })
    return (output.get("hookSpecificOutput") or {}).get("additionalContext") or ""


def _contract_id_named_in(context: str) -> str:
    for line in context.splitlines():
        if line.startswith("contract_id: "):
            return line.split(":", 1)[1].strip()
    return ""


def test_a_resume_of_a_closed_contract_names_its_continuation_at_the_first_call(db, tmp_path):
    _close(db, FIRST_CONTRACT)

    assert _send_resume("Approval granted. Run it now.") == {}, (
        "the hook must leave the SendMessage input as written"
    )

    context = _resumed_call_context(tmp_path)
    assert RESUMED_HEADING in context, context
    live = _contract_id_named_in(context)
    assert live and live != FIRST_CONTRACT, context
    assert f"continues:   {FIRST_CONTRACT}" in context
    assert _row(db, live)["continues_handoff_id"] == _row(db, FIRST_CONTRACT)["id"]

    assert RESUMED_HEADING not in _resumed_call_context(tmp_path), (
        "the block is delivered once, at the first call after the resume"
    )


def test_a_resume_of_an_open_contract_names_the_live_contract_at_the_first_call(db, tmp_path):
    assert _send_resume("Heads-up: the base branch moved.") == {}

    context = _resumed_call_context(tmp_path)
    assert RESUMED_HEADING in context, context
    assert _contract_id_named_in(context) == FIRST_CONTRACT
    assert "continues:" not in context
