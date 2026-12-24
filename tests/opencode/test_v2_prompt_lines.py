"""AC-8 on OpenCode 2, through the bridge in process: each main-session message carries the per-prompt lines, each news line once."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from tests.conftest import copy_bootstrapped_db

_ROOT = Path(__file__).resolve().parents[2]
for _path in (str(_ROOT), str(_ROOT / "hooks"), str(_ROOT / "opencode")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

MAIN = "ses-main-lines"
PREFERENCE = {"name": "user_pref_spanish", "workspace": "_gaia_user", "type": "user", "kind": "preference",
              "surface": "conversation", "description": "answer in Spanish", "body": "b"}


@pytest.fixture
def isolated(tmp_path, monkeypatch, bootstrapped_db_template):
    data = tmp_path / "data"
    db = copy_bootstrapped_db(bootstrapped_db_template, data / "gaia.db")
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GAIA_DATA_DIR", str(data))
    monkeypatch.setenv("GAIA_DB", str(db))
    monkeypatch.setenv("GAIA_HOST", "opencode")
    monkeypatch.chdir(tmp_path)
    return db


@pytest.fixture
def preference(monkeypatch):
    monkeypatch.setattr("gaia.store.reader.user_memory_rows", lambda *args, **kwargs: [PREFERENCE])


def _lines() -> str:
    import bridge

    return bridge.handle({"event": "chat.prompt", "sessionID": MAIN, "main": True, "server": "s"})["additional_context"]


def _heartbeat() -> float:
    from modules.session import session_registry

    return session_registry._load_registry()["sessions"][MAIN]["last_heartbeat"]


def test_every_user_message_carries_the_conversation_preferences(isolated, preference):
    lines = [_lines() for _ in range(3)]

    assert all("answer in Spanish" in line for line in lines)


def test_the_register_reminder_stops_once_the_main_session_loads_human_register(isolated, preference):
    import bridge

    before = _lines()
    bridge.handle({"event": "tool.execute.after", "sessionID": MAIN, "tool": "skill", "id": "call-1",
                   "input": {"id": "human-register"}, "result": {"output": "", "exitCode": 0}})

    assert "human-register" in before
    assert "human-register" not in _lines()


def test_a_due_notification_shows_on_the_next_message_once(isolated, monkeypatch):
    _lines()
    monkeypatch.setattr("gaia.store.reader.due_now", lambda workspace=None: [
        {"id": 7, "kind": "reminder", "headline": "load the timesheet", "due_at": "2026-12-18T17:00:00Z"},
    ])

    shown, again = _lines(), _lines()

    assert "1 notification due" in shown and "load the timesheet" in shown
    assert "notification" not in again


def test_a_memory_row_another_session_changed_shows_on_the_next_message_once(isolated):
    from gaia.store.writer import upsert_memory

    _lines()
    upsert_memory("_gaia_user", "user_fact_elsewhere", type="user", kind="fact",
                  description="written by another session", body="b")

    shown, again = _lines(), _lines()

    assert "~ user memory changed:" in shown and "written by another session" in shown
    assert "memory changed" not in again


def test_a_specialists_unread_conclusion_shows_on_the_next_message_once(isolated, monkeypatch):
    rows: list = []
    monkeypatch.setattr("gaia.conclusions._session_rows", lambda session_id: list(rows))
    _lines()
    rows.append({"id": 1, "contract_id": "a1.c1", "harness_agent_id": "ses-child", "agent_state": "COMPLETE",
                 "raw_handoff_json": json.dumps({"conclusion": "the gate passes"})})

    shown, again = _lines(), _lines()

    assert "ses-child: closed COMPLETE, conclusion: the gate passes" in shown
    assert "conclusion" not in again


def test_the_registry_is_refreshed_on_each_message_and_at_turn_end(isolated):
    import bridge
    from modules.session import session_registry

    _lines()
    for stamp in (_lines, lambda: bridge.handle({"event": "session.idle", "sessionID": MAIN})):
        registry = session_registry._load_registry()
        registry["sessions"][MAIN]["last_heartbeat"] = 0
        session_registry._save_registry(registry)
        stamp()
        assert _heartbeat() > 0


def test_a_subagent_result_reaches_the_parent_without_a_prompt_hook_so_it_carries_no_lines():
    """Recorded on 2.6.1: the root's prompt hook fires for its one user message, not for the results its children return."""
    recording = _ROOT / "tests" / "opencode" / "fixtures" / "v2-2.6.1" / "run6-depth2-idle.jsonl"
    records = [json.loads(line) for line in recording.read_text().splitlines()]
    root = next(r["sessionID"] for r in records if r.get("kind") == "session.prompt" and r.get("depth") == 0)
    results = [r for r in records if r.get("kind") == "event" and "background-result" in r.get("data", "")
               and root in r.get("data", "")]

    assert results
    assert [r for r in records if r.get("kind") == "session.prompt" and r.get("sessionID") == root] == [
        next(r for r in records if r.get("kind") == "session.prompt" and r.get("sessionID") == root)
    ]
