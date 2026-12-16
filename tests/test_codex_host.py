"""Real hook processes and shared database. No live consent or remote commands."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from gaia.approvals import core, store

ROOT = Path(__file__).resolve().parents[1]


def hook(tmp_path, kind, **fields):
    raw = dict(session_id="session", turn_id="turn", cwd=str(tmp_path), hook_event_name=kind, **fields)
    run = subprocess.run(
        [sys.executable, str(ROOT / "codex/hook.py")],
        input=json.dumps(raw),
        cwd=tmp_path,
        env=dict(os.environ, GAIA_DATA_DIR=str(tmp_path)),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(run.stdout).get("hookSpecificOutput", {})


def test_lifecycle(tmp_path):
    assert "Gaia" in hook(tmp_path, "SessionStart")["additionalContext"]
    hook(tmp_path, "UserPromptSubmit", prompt="Test")
    assert "Gaia" in hook(tmp_path, "SubagentStart", agent_id="child")["additionalContext"]
    hook(tmp_path, "SubagentStop", agent_id="child", last_assistant_message="APPROVAL_REQUEST")
    for name in ("PreCompact", "PostCompact", "Stop", "SessionEnd"):
        hook(tmp_path, name)
    hook(tmp_path, "SessionStart", source="resume")
    assert "paused" in hook(tmp_path, "UserPromptSubmit")["additionalContext"]
    assert not (tmp_path / ".claude").exists()


@pytest.mark.parametrize("name", ["Bash", "exec_command", "apply_patch", "mcp__other__run", "Write"])
def test_unverified_tool(tmp_path, name):
    response = hook(
        tmp_path,
        "PreToolUse",
        tool_use_id="id",
        tool_name=name,
        tool_input={"cmd": "Set-Content mark x", "command": "Set-Content mark x", "approved": True},
    )
    assert response["permissionDecision"] == "deny"


def test_invalid_input(tmp_path):
    assert hook(tmp_path, "PreToolUse")["permissionDecision"] == "deny"


def test_demo_signal_only_in_lab(tmp_path):
    from codex.install import demo_config

    assert hook(tmp_path, "UserPromptSubmit", prompt="Prueba Gaia") == {}
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex/config.toml").write_bytes(demo_config())
    assert hook(tmp_path, "UserPromptSubmit", prompt="Otra pregunta") == {}
    first = hook(tmp_path, "UserPromptSubmit", prompt="Prueba Gaia")["additionalContext"]
    second = hook(tmp_path, "UserPromptSubmit", prompt="Prueba Gaia")["additionalContext"]
    assert "GAIA-" in first and "gaia_preview_approval" in first and first != second


def test_call_identity(tmp_path):
    args = dict(tool_name="update_plan", tool_use_id="call", tool_input={"plan": []})
    assert "permissionDecision" not in hook(tmp_path, "PreToolUse", **args)
    assert hook(tmp_path, "PreToolUse", **args)["permissionDecision"] == "deny"
    hook(tmp_path, "PostToolUse", **dict(args, tool_input={"plan": ["changed"]}), tool_response={"exit_code": 0})
    for body in ("Exit code 0", {"exit_code": 0}):
        hook(tmp_path, "PostToolUse", **args, tool_response=body)
    with closing(sqlite3.connect(tmp_path / "codex/events.sqlite")) as con:
        assert con.execute("SELECT outcome FROM events WHERE kind='PostToolUse'").fetchall() == [("unknown",)]


@pytest.mark.parametrize(("code", "expected"), [(0, "success"), (7, "failed")])
def test_structured_result(tmp_path, code, expected):
    args = dict(tool_name="update_plan", tool_use_id="result", tool_input={"plan": []})
    assert hook(tmp_path, "PreToolUse", **args) == {}
    assert hook(tmp_path, "PostToolUse", **args, tool_response={"exit_code": code}) == {}
    with closing(sqlite3.connect(tmp_path / "codex/events.sqlite")) as con:
        assert con.execute("SELECT outcome FROM events WHERE kind='PostToolUse'").fetchall() == [(expected,)]


@pytest.mark.skipif(not shutil.which("pwsh"), reason="Marker test requires PowerShell")
def test_simulated_consent_real_marker(tmp_path, monkeypatch):
    """Synthetic presentation only. This path is never connected to the host."""
    db = tmp_path / "gaia.db"
    monkeypatch.setenv("GAIA_DB", str(db))
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path))
    with closing(sqlite3.connect(db)) as con:
        con.executescript((ROOT / "gaia/store/schema.sql").read_text(encoding="utf8"))
    command = "Add-Content marker.txt once"
    identity = dict(session_id="session", agent_id="developer", turn="child")
    payload = core.seal_request(
        "command_set",
        [
            dict(
                command=command, cwd=str(tmp_path), does="Append a line.", impact="Creates a test file.", expect_exit=[]
            )
        ],
        what="Local test",
        question="Append?",
        rollback="Delete test file.",
        verification="Read the marker.",
        shared_state="None.",
        **identity,
    )
    approval = store.insert_requested(payload, agent_id="developer", session_id="session")
    core.record_presentation(approval, native_ref="test", session_id="parent", agent_id="orchestrator")

    def attempt(call, **changes):
        fields = dict(identity, cwd=str(tmp_path), command=command)
        fields.update(changes)
        reservation = core.match_command(tool_use_id=call, **fields)
        if reservation:
            assert fields == dict(identity, cwd=str(tmp_path), command=command)
            subprocess.run(["pwsh", "-NoProfile", "-Command", command], cwd=tmp_path, check=True)
            core.close_command(approval, session_id="session", tool_use_id=call, exit_code=0)
        return reservation

    marker = tmp_path / "marker.txt"
    assert not attempt("before") and not marker.exists()
    assert core.decide(native_ref="test", session_id="parent", option_key="approve").status == "activated"
    for i, change in enumerate(
        [
            dict(session_id="other"),
            dict(agent_id="other"),
            dict(turn="other"),
            dict(cwd=str(tmp_path.parent)),
            dict(command=command + " more"),
        ]
    ):
        assert not attempt(f"changed{i}", **change)
    assert not marker.exists()
    assert attempt("once")
    assert not attempt("twice")
    assert marker.read_text().splitlines() == ["once"]
