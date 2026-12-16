"""A dispatch to a seeded specialist names its project, or says it has none, before its row is born."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_REPO_ROOT / "hooks"), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters.claude_code import ClaudeCodeAdapter  # noqa: E402
from adapters.opencode import OpenCodeAdapter  # noqa: E402
from modules.tools.task_validator import NATIVE_AGENTS  # noqa: E402
from tests.fixtures.agent_ids import valid_agent_id  # noqa: E402
from tests.hooks.test_update_contracts_on_close import (  # noqa: E402
    DISPATCH_WORKSPACE,
    HOOK_CWD_WORKSPACE,
    PROJECT,
    _seed_project,
)

AGENT = "gaia-system"
SESSION = "sess-project-token"
BOTH_FORMS = ("project=NAME", "project=none")


@pytest.fixture(autouse=True)
def _session_at_the_workspace_root(tmp_path, monkeypatch):
    """The orchestrator dispatches from ``ws`` while the project lives in ``me``."""
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia-data"))
    monkeypatch.delenv("GAIA_DB", raising=False)
    monkeypatch.delenv("GAIA_DISPATCH_AGENT", raising=False)
    monkeypatch.setenv("GAIA_WORKSPACE", HOOK_CWD_WORKSPACE)
    monkeypatch.setattr(ClaudeCodeAdapter, "CONTEXT_CACHE_DIR", tmp_path / "ctx")
    monkeypatch.setattr(ClaudeCodeAdapter, "RESUME_MAP_CACHE_DIR", tmp_path / "resume-map")
    monkeypatch.setattr(
        OpenCodeAdapter, "_is_attested_control_plane", classmethod(lambda cls, event: True),
    )
    ClaudeCodeAdapter._maybe_birth_dispatched_row({"prompt": "bootstrap"}, AGENT, "sess-boot")
    _seed_project(tmp_path / "gaia-data" / "gaia.db", AGENT)
    assert DISPATCH_WORKSPACE != HOOK_CWD_WORKSPACE


def _claude_dispatch(prompt: str, agent: str = AGENT, call_id: str = "toolu_dispatch"):
    adapter = ClaudeCodeAdapter()
    return adapter.adapt_pre_tool_use(adapter.parse_event(json.dumps({
        "hook_event_name": "PreToolUse", "session_id": SESSION, "tool_use_id": call_id,
        "tool_name": "Agent",
        "tool_input": {"subagent_type": agent, "description": "dispatch", "prompt": prompt},
    })))


def _opencode_dispatch(prompt: str, call_id: str, task_id: str | None = None):
    args = {"subagent_type": AGENT, "description": "dispatch", "prompt": prompt}
    if task_id:
        args["task_id"] = task_id
    adapter = OpenCodeAdapter()
    return adapter.adapt_pre_tool_use(adapter.parse_event(json.dumps({
        "event": "tool.execute.before", "sessionID": SESSION, "callID": call_id,
        "tool": "task", "args": args,
    })))


def _born(tmp_path, call_id: str) -> list:
    con = sqlite3.connect(str(tmp_path / "gaia-data" / "gaia.db"))
    try:
        return [row[0] for row in con.execute(
            "SELECT dispatch_project FROM agent_contract_handoffs WHERE dispatch_tool_use_id = ?",
            (call_id,),
        )]
    finally:
        con.close()


def test_a_seeded_dispatch_with_no_project_token_is_denied_with_both_forms(tmp_path):
    response = _claude_dispatch("find out why the hook times out")

    assert response.exit_code == 2
    for form in BOTH_FORMS:
        assert form in response.output
    assert _born(tmp_path, "toolu_dispatch") == [], "a refused dispatch births no row"


def test_an_unknown_project_is_denied_with_the_names_the_store_holds(tmp_path):
    response = _claude_dispatch("project=gaai find out why the hook times out")

    assert response.exit_code == 2
    assert "project=gaai" in response.output
    assert PROJECT in response.output.replace("project=gaai", "")
    for form in BOTH_FORMS:
        assert form in response.output
    assert _born(tmp_path, "toolu_dispatch") == []


@pytest.mark.parametrize("prompt, stamped", [
    (f"project={PROJECT} find out why the hook times out", f"{PROJECT} (/repos/{PROJECT})"),
    ("project=none what does this machine run", None),
])
def test_a_named_project_and_none_are_allowed_and_stamp_the_row(tmp_path, prompt, stamped):
    response = _claude_dispatch(prompt)

    assert response.exit_code == 0, response.output
    assert _born(tmp_path, "toolu_dispatch") == [stamped]


@pytest.mark.parametrize("token", ["acme_platform", "Acme-Platform", "ACME_PLATFORM"])
def test_a_token_spelled_in_another_case_or_separator_names_the_stored_project(tmp_path, token):
    con = sqlite3.connect(str(tmp_path / "gaia-data" / "gaia.db"))
    try:
        con.execute(
            "INSERT INTO projects (workspace, name, path, status) VALUES (?, ?, ?, 'active')",
            (DISPATCH_WORKSPACE, "acme-platform", "/repos/acme-platform"),
        )
        con.execute(
            "INSERT INTO project_context (project_identity, contract_name, payload, updated_at) "
            "VALUES ('/repos/acme-platform', 'project_identity', ?, '2026-12-11T00:00:00Z')",
            (json.dumps({"acme_platform": {"name": "acme-platform", "local_path": "/repos/acme-platform"}}),),
        )
        con.commit()
    finally:
        con.close()

    response = _claude_dispatch(f"project={token} find out why the hook times out")

    assert response.exit_code == 0, response.output
    assert _born(tmp_path, "toolu_dispatch") == ["acme-platform (/repos/acme-platform)"]


def test_a_host_native_dispatch_is_not_asked_for_the_token():
    for agent in NATIVE_AGENTS:
        response = _claude_dispatch("host_native=message look up how hooks are configured", agent=agent)

        assert response.exit_code == 0, (agent, response.output)


def test_a_claude_code_resume_is_not_asked_for_the_token():
    adapter = ClaudeCodeAdapter()
    response = adapter.adapt_pre_tool_use(adapter.parse_event(json.dumps({
        "hook_event_name": "PreToolUse", "session_id": SESSION, "tool_use_id": "toolu_resume",
        "tool_name": "SendMessage",
        "tool_input": {"to": valid_agent_id("resumed-turn"), "message": "run the approved set"},
    })))

    assert response.exit_code == 0, response.output


def test_opencode_is_refused_and_allowed_by_the_same_rule(tmp_path):
    refused = _opencode_dispatch("find out why the hook times out", "call-refused")
    allowed = _opencode_dispatch(f"project={PROJECT} find out why the hook times out", "call-allowed")

    assert refused.output["action"] == "deny"
    for form in BOTH_FORMS:
        assert form in refused.output["reason"]
    assert _born(tmp_path, "call-refused") == []
    assert allowed.output["action"] == "allow", allowed.output
    assert "# Your Contract" in allowed.output["updated_input"]["prompt"]
    assert _born(tmp_path, "call-allowed") == [f"{PROJECT} (/repos/{PROJECT})"]


def test_an_opencode_resume_by_task_id_is_not_asked_for_the_token(tmp_path):
    response = _opencode_dispatch("run the approved set", "call-resume", task_id="ses_existing_child")

    assert response.output["action"] == "allow", response.output
    assert len(_born(tmp_path, "call-resume")) == 1
