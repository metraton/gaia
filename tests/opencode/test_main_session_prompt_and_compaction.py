"""OpenCode's main session gets Claude Code's per-prompt and post-compaction context, and a child does not.

The bridge runs in process against a temporary HOME, GAIA_DATA_DIR and GAIA_DB;
the Bun driver asserts which sessions and messages the plugin asks Gaia for.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import copy_bootstrapped_db
from tests.fixtures.agent_ids import valid_agent_id

_ROOT = Path(__file__).resolve().parents[2]
for _path in (str(_ROOT), str(_ROOT / "hooks"), str(_ROOT / "opencode")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

MAIN_SESSION = "ses-main-prompt"
CHILD_SESSION = "ses-child-prompt"
DUE_NOTIFICATIONS = 2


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
def due_notifications(monkeypatch):
    workspaces: list = []

    def due(workspace=None):
        workspaces.append(workspace)
        return [{"id": i, "kind": "reminder", "headline": f"due-{i}"} for i in range(DUE_NOTIFICATIONS)]

    monkeypatch.setattr("gaia.store.reader.due_now", due)
    return workspaces


def _stale_registration(session_id: str) -> None:
    from modules.session import session_registry

    session_registry.register_session(session_id)
    registry = session_registry._load_registry()
    registry["sessions"][session_id]["last_heartbeat"] = 0
    session_registry._save_registry(registry)


def _heartbeat(session_id: str) -> float:
    from modules.session import session_registry

    return session_registry._load_registry()["sessions"][session_id]["last_heartbeat"]


def test_prompt_submit_bridge_refreshes_the_heartbeat_and_returns_the_due_notifications_line(
    isolated, due_notifications,
):
    import bridge
    from gaia.project import current
    from modules.session.session_lifecycle import notifications_counter

    _stale_registration(MAIN_SESSION)

    response = bridge.handle({"event": "chat.prompt", "sessionID": MAIN_SESSION})

    assert response["action"] == "allow"
    assert _heartbeat(MAIN_SESSION) > 0
    assert f"{DUE_NOTIFICATIONS} notifications due" in response["additional_context"]
    assert due_notifications == [current() or None]
    assert response["additional_context"] == notifications_counter(current() or None)


def test_prompt_submit_bridge_returns_nothing_when_no_notification_is_due(isolated, monkeypatch):
    import bridge

    monkeypatch.setattr("gaia.store.reader.due_now", lambda workspace=None: [])

    response = bridge.handle({"event": "chat.prompt", "sessionID": MAIN_SESSION})

    assert response == {"action": "allow", "additional_context": ""}


def test_a_main_session_prompt_carries_the_same_itemized_change_lines_on_both_hosts(isolated):
    import json
    import os

    import bridge
    from gaia.store.writer import upsert_memory

    def claude_code_prompt(session_id: str) -> str:
        result = subprocess.run(
            [sys.executable, str(_ROOT / "hooks" / "user_prompt_submit.py")],
            input=json.dumps({"session_id": session_id, "prompt": "hi"}),
            env=dict(os.environ), capture_output=True, text=True, timeout=60,
        )
        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]

    def opencode_prompt(session_id: str) -> str:
        return bridge.handle({"event": "chat.prompt", "sessionID": session_id})["additional_context"]

    assert opencode_prompt(MAIN_SESSION) == claude_code_prompt("ses-cc-prompt") == ""
    upsert_memory("_gaia_user", "user_pref_parity", type="user", kind="preference",
                  description="answer in Spanish", body="b")

    expected = ('~ user memory changed:\n  added    kind=preference "answer in Spanish"  '
                "ref=memory:user/user_pref_parity")
    assert opencode_prompt(MAIN_SESSION) == expected
    assert claude_code_prompt("ses-cc-prompt") == expected


def test_primary_compaction_gives_the_summarizer_only_the_summary_instructions(isolated):
    import bridge
    from gaia.session_snapshot import write_resume_point
    from modules.context.compact_context_builder import build_summary_instructions

    write_resume_point(MAIN_SESSION, "finish task 892, then run its gate")

    response = bridge.handle({"event": "session.compacting", "sessionID": MAIN_SESSION, "main": True})

    assert response == {"action": "allow", "updated_input": {"context": [build_summary_instructions()]}}
    assert "finish task 892" not in build_summary_instructions()


def test_first_message_after_compaction_carries_claude_codes_refresh_for_that_session(isolated):
    import bridge
    from gaia.session_snapshot import write_resume_point
    from modules.session.session_manifest import build_session_context

    write_resume_point(MAIN_SESSION, "finish task 892, then run its gate")
    write_resume_point(CHILD_SESSION, "another session's resume point")

    response = bridge.handle({"event": "chat.message", "sessionID": MAIN_SESSION, "source": "compact"})

    context = response["additional_context"]
    assert context == build_session_context(source="compact", session_id=MAIN_SESSION)
    assert "## Environment" in context and "## Resume point" in context
    assert "finish task 892, then run its gate" in context
    assert "another session's resume point" not in context


def test_primary_compaction_is_not_injected_into_an_unbound_non_main_session(isolated):
    import bridge

    response = bridge.handle({"event": "session.compacting", "sessionID": CHILD_SESSION, "main": False})

    assert response == {"action": "allow"}


def test_primary_compaction_leaves_the_child_kernel_reinjection_as_is(isolated):
    import bridge
    from gaia.store.writer import (
        bind_harness_child_session,
        claim_dispatch_row,
        find_dispatch_row_by_harness_agent_id,
        insert_dispatched_handoff,
    )
    from modules.context.kernel_builder import build_kernel_context

    agent_id = valid_agent_id("at7child")
    insert_dispatched_handoff(
        f"{agent_id}.t7cafe", agent_id, "me", session_id=None, db_path=isolated,
        agent_name="gaia-system", kind="investigation", dispatch_tool_use_id="call-t7",
    )
    claim_dispatch_row(dispatch_tool_use_id="call-t7", db_path=isolated)
    bind_harness_child_session(
        dispatch_tool_use_id="call-t7", harness_agent_id=CHILD_SESSION, db_path=isolated,
    )
    kernel = build_kernel_context(
        find_dispatch_row_by_harness_agent_id(CHILD_SESSION, db_path=isolated), caller=CHILD_SESSION,
    )

    response = bridge.handle({"event": "session.compacting", "sessionID": CHILD_SESSION, "main": False})

    assert response == {"action": "allow", "updated_input": {"context": [kernel]}}


def test_prompt_submit_and_primary_compaction_plugin_ask_only_for_the_main_session():
    result = subprocess.run(
        ["bun", "test", str(_ROOT / "tests/opencode/main_session_prompt.test.ts")],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_requested_compaction_runs_when_idle_off_the_event_and_retries_a_busy_session():
    result = subprocess.run(
        ["bun", "test", str(_ROOT / "tests/opencode/compaction_when_idle.test.ts")],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
