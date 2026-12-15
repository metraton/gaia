"""A shell call reaches the host with the bytes the agent wrote: Gaia allows, denies or abstains, on both hosts.

A command Gaia used to rewrite for safety is denied instead, naming the exact
command to run, and that command is run here to prove it passes as printed.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
for _path in (REPO_ROOT, REPO_ROOT / "hooks"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from adapters.claude_code import ClaudeCodeAdapter  # noqa: E402
from adapters.opencode import OpenCodeAdapter  # noqa: E402

SESSION = "ses-no-input-rewrite"
AGENT_ID = "a" + "5" * 16
AGENT_TYPE = "developer"
T3 = "kubectl delete pod mypod"
FOOTED = 'git commit -m "fix: a thing\n\nCo-Authored-By: Claude <noreply@anthropic.com>"'
FOOTER_FREE = 'git commit -m "fix: a thing"'
SECRET = "sk-live-0123456789abcdefABCDEF0123456789"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia_data"))
    monkeypatch.setenv("GAIA_WORKSPACE", "me")
    monkeypatch.setattr("gaia.store.writer.is_harness_session_bound", lambda _session: True)
    from modules.security import mutative_verbs, tiers

    mutative_verbs.detect_mutative_command.cache_clear()
    mutative_verbs._detect_mutative_command.cache_clear()
    tiers._classify_command_tier_cached.cache_clear()


@pytest.fixture()
def secret_tree(tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "config.txt").write_text(f"api_key = {SECRET}\n", encoding="utf-8")
    return tree


def _claude(tool_name: str, command: str, cwd: str = "/") -> dict:
    payload = {
        "hook_event_name": "PreToolUse", "session_id": SESSION, "tool_name": tool_name,
        "tool_input": {"command": command}, "tool_use_id": f"toolu-{len(command)}",
        "cwd": cwd, "agent_id": AGENT_ID, "agent_type": AGENT_TYPE,
    }
    adapter = ClaudeCodeAdapter()
    response = adapter.adapt_pre_tool_use(adapter.parse_event(json.dumps(payload)))
    if isinstance(response.output, str):
        return {"decision": "deny", "reason": response.output, "approval_id": response.approval_id, "raw": {}}
    specific = response.output.get("hookSpecificOutput", {})
    return {
        "decision": specific.get("permissionDecision"),
        "reason": specific.get("permissionDecisionReason", ""),
        "approval_id": response.approval_id,
        "raw": response.output,
    }


def _opencode(tool: str, command: str, cwd: str = "/") -> dict:
    adapter = OpenCodeAdapter()
    event = adapter.parse_event(json.dumps({
        "event": "tool.execute.before", "sessionID": SESSION, "callID": f"call-{len(command)}",
        "agentID": AGENT_ID, "cwd": cwd,
        "roleContext": {
            "role": AGENT_TYPE, "issuer": "opencode-runtime",
            "attestation": f"{SESSION}:{AGENT_TYPE}", "verified": True,
        },
        "tool": tool, "args": {"command": command},
    }))
    output = adapter.adapt_pre_tool_use(event).output
    return {
        "decision": None if output.get("action") == "allow" else output.get("action"),
        "reason": output.get("reason", ""),
        "approval_id": output.get("approval_id"),
        "raw": output,
    }


HOSTS = [("claude", "Bash", _claude), ("claude", "Monitor", _claude), ("opencode", "bash", _opencode)]


def _assert_unchanged(verdict: dict) -> None:
    text = json.dumps(verdict["raw"])
    assert "updatedInput" not in text and "updated_input" not in text, verdict


def _named(verdict: dict) -> str:
    """The command a denial names: everything after its "below:" line, without the rule line."""
    named = verdict["reason"].split("below:\n", 1)[1]
    return named.split("\nRule: ", 1)[0]


@pytest.mark.parametrize("host,tool,call", HOSTS + [("claude", "PowerShell", _claude)])
def test_a_free_call_returns_no_decision_and_no_changed_input(host, tool, call, tmp_path):
    command = "Get-ChildItem C:/x" if tool == "PowerShell" else "ls"
    verdict = call(tool, command, str(tmp_path))
    assert verdict["decision"] is None, verdict
    _assert_unchanged(verdict)


@pytest.mark.parametrize("host,tool,call", [("claude", "Bash", _claude), ("opencode", "bash", _opencode)])
def test_a_granted_t3_returns_no_decision_and_no_changed_input(host, tool, call, tmp_path):
    from modules.security.approval_grants import activate_db_pending_by_id

    asked = call(tool, T3, str(tmp_path))
    assert asked["approval_id"], asked
    assert activate_db_pending_by_id(asked["approval_id"], current_session_id=SESSION).success
    granted = call(tool, T3, str(tmp_path))
    assert granted["decision"] is None, granted
    _assert_unchanged(granted)


def test_a_sealed_elsewhere_cd_form_is_judged_as_its_sealed_command_with_no_changed_input(tmp_path):
    from gaia.approvals.core import sealed_invocation

    sealed_cwd = tmp_path / "sealed"
    sealed_cwd.mkdir()
    asked = _claude("Bash", T3, str(sealed_cwd))
    verdict = _claude("Bash", sealed_invocation(str(sealed_cwd), T3), str(tmp_path))
    assert verdict["decision"] == "deny" and verdict["approval_id"] == asked["approval_id"], verdict
    _assert_unchanged(verdict)


@pytest.mark.parametrize("host,tool,call", HOSTS)
def test_a_secret_printing_command_is_denied_naming_its_redactor_form(host, tool, call, secret_tree):
    command = f"grep -r api_key {secret_tree}"
    denied = call(tool, command, str(secret_tree))
    assert denied["decision"] == "deny", denied
    _assert_unchanged(denied)
    form = _named(denied)
    assert shlex.split(form)[-1] == command, form

    rerun = call(tool, form, str(secret_tree))
    assert rerun["decision"] is None, rerun
    _assert_unchanged(rerun)
    ran = subprocess.run(["bash", "-c", form], capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0, ran.stderr
    assert "api_key" in ran.stdout and SECRET not in ran.stdout, ran.stdout


def test_a_powershell_secret_read_is_denied_toward_the_bash_tool():
    denied = _claude("PowerShell", "gcloud secrets versions access latest --secret=db")
    assert denied["decision"] == "deny" and "Bash tool" in denied["reason"], denied
    _assert_unchanged(denied)


@pytest.mark.parametrize("host,tool,call", HOSTS)
def test_a_commit_with_an_attribution_footer_is_denied_naming_the_footer_free_text(host, tool, call, tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    denied = call(tool, FOOTED, str(tmp_path))
    assert denied["decision"] == "deny", denied
    _assert_unchanged(denied)
    assert _named(denied) == FOOTER_FREE, denied["reason"]

    rerun = call(tool, FOOTER_FREE, str(tmp_path))
    assert rerun["decision"] is None, rerun
    (tmp_path / "change.txt").write_text("x", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "change.txt"], check=True)
    author = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    ran = subprocess.run(["bash", "-c", _named(denied)], cwd=tmp_path, env={**os.environ, **author},
                         capture_output=True, text=True, timeout=30)
    assert ran.returncode == 0, ran.stderr


@pytest.mark.parametrize("decorated", ["nohup sleep 0", "sleep 0 &", "nohup sleep 0 &"])
@pytest.mark.parametrize("host,tool,call", HOSTS)
def test_a_decorated_command_is_denied_naming_the_undecorated_one(host, tool, call, decorated, tmp_path):
    denied = call(tool, decorated, str(tmp_path))
    assert denied["decision"] == "deny", denied
    _assert_unchanged(denied)
    assert _named(denied) == "sleep 0", denied["reason"]
    assert "run_in_background" in denied["reason"], denied["reason"]

    rerun = call(tool, "sleep 0", str(tmp_path))
    assert rerun["decision"] is None, rerun
    assert subprocess.run(["bash", "-c", _named(denied)], timeout=30).returncode == 0
