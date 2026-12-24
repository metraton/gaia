"""A call auto mode refuses (PermissionDenied, never PostToolUseFailure) gives its signature back at once, and every refusal says why."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.hooks.test_terminal_event_close import (  # noqa: F401 - the fixture is used by name
    AGENT_TYPE,
    SESSION,
    _adapter,
    _approved_set,
    _grant,
    _pre,
    _subagent_event,
    host,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
PUSH, MERGE = "git push origin feat/x", "gh pr merge 1"
AUTO_MODE_REASON = "A hook changed this call's input after auto mode reviewed it"


def _permission_denied(adapter, command: str, tool_use_id: str, repo: str) -> None:
    adapter.adapt_post_tool_use(_subagent_event(
        adapter, "PermissionDenied", command, tool_use_id, repo,
        permission_mode="auto", reason=AUTO_MODE_REASON,
    ))


def _noops(approval_id: str) -> list[dict]:
    from gaia.approvals.store import get_history

    return [
        json.loads(event["metadata_json"] or "{}")
        for event in get_history(approval_id) if event["event_type"] == "NOOP"
    ]


def _show(host, approval_id: str) -> str:
    env = {key: value for key, value in os.environ.items()
           if key != "GAIA_DB" and not key.startswith("CLAUDE")}
    env["GAIA_DATA_DIR"] = str(host["db"].parent)
    result = subprocess.run(
        [sys.executable, str(_REPO_ROOT / "bin" / "gaia"), "approvals", "show", approval_id],
        env=env, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_a_set_item_auto_mode_refused_is_released_and_the_same_turn_retries_at_once(host):
    repo, adapter = host["repo"], _adapter()
    approval_id = _approved_set(repo)

    ran = _pre(adapter, PUSH, "toolu_refused", repo)
    assert ran is not None
    _permission_denied(adapter, ran, "toolu_refused", repo)

    grant = _grant(host["db"], approval_id)
    assert (grant["status"], grant["next_index"], grant["reservation_tool_use_id"]) == ("PENDING", 0, None)
    assert _pre(adapter, PUSH, "toolu_retry", repo) is not None, "the retry is not held for the window"

    [refusal] = [noop for noop in _noops(approval_id) if noop["call_id"] == "toolu_refused"]
    assert refusal["reason_code"] == "host_denied_before_execution"
    assert refusal["detail"] == AUTO_MODE_REASON
    shown = _show(host, approval_id)
    assert "toolu_refused" in shown and AUTO_MODE_REASON in shown


def test_a_single_grant_auto_mode_refused_is_restored(host):
    from gaia.approvals import core, store
    from modules.tools.bash_validator import _build_sealed_payload
    from tests.hooks.test_terminal_event_close import AGENT_ID

    repo, adapter = host["repo"], _adapter()
    payload = _build_sealed_payload(
        PUSH, "push", "MUTATIVE", agent_type=AGENT_TYPE, cwd=repo, session_id=SESSION, turn=AGENT_ID,
    )
    approval_id = store.insert_requested(payload, agent_id=AGENT_TYPE, session_id=SESSION)
    core.record_presentation(approval_id, native_ref="toolu_q1", session_id=SESSION, agent_id="gaia-orchestrator")
    assert core.decide(native_ref="toolu_q1", option_key="approve", session_id=SESSION).status == "activated"

    ran = _pre(adapter, PUSH, "toolu_refused", repo)
    assert ran is not None
    _permission_denied(adapter, ran, "toolu_refused", repo)

    assert _grant(host["db"], approval_id)["status"] == "PENDING"
    assert _pre(adapter, PUSH, "toolu_retry", repo) is not None


@pytest.mark.parametrize("check", ["held", "directory", "order"])
def test_a_refused_approved_item_records_its_check_and_operands(host, tmp_path, check):
    repo, adapter = host["repo"], _adapter()
    approval_id = _approved_set(repo)
    other = tmp_path / "elsewhere"
    other.mkdir()

    if check == "held":
        assert _pre(adapter, PUSH, "toolu_holder", repo) is not None
        assert _pre(adapter, PUSH, "toolu_refused", repo) is None
    elif check == "directory":
        assert _pre(adapter, PUSH, "toolu_refused", str(other)) is None
    else:
        assert _pre(adapter, MERGE, "toolu_refused", repo) is None

    [noop] = [noop for noop in _noops(approval_id) if noop["call_id"] == "toolu_refused"]
    assert noop["reason_code"] == "plan_command_not_reserved"
    refusal = noop["refusal"]
    assert refusal["check"] == check
    if check == "held":
        assert refusal["tool_use_id"] == "toolu_holder"
        assert refusal["age_seconds"] >= 0
    elif check == "directory":
        assert (refusal["sealed"], refusal["call"]) == (repo, str(other))
    else:
        assert (refusal["index"], refusal["next_index"]) == (1, 0)
    assert f"refused by {check}" in _show(host, approval_id)


def test_permission_denied_is_registered_for_every_shell_channel():
    hooks = json.loads((_REPO_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    manifest = json.loads((_REPO_ROOT / "build" / "gaia.manifest.json").read_text(encoding="utf-8"))
    for matchers in (
        [entry["matcher"] for entry in hooks["PermissionDenied"]],
        [entry["matcher"] for entry in manifest["hooks"]["matchers"]["PermissionDenied"]],
    ):
        assert matchers == ["Bash|PowerShell|Monitor|mcp__.*"]
    [entry] = hooks["PermissionDenied"]
    assert entry["hooks"][0]["command"].endswith('/hooks/post_tool_use.py"')
