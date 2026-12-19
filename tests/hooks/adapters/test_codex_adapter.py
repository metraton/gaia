"""The registry's Codex adapter parses every measured Codex 0.178.0 payload, knows the tool names it carries, and refuses an unchecked patch."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "hooks") not in sys.path:
    sys.path.insert(0, str(ROOT / "hooks"))

from adapters.codex import PATCH_UNGATED, CodexAdapter, is_codex_tool  # noqa: E402
from adapters.registry import get_adapter  # noqa: E402
from adapters.types import HookEventType, HostCapability  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "codex"
PARSED_EVENTS = {member.value for member in HookEventType}
PAYLOADS = sorted(
    path for folder in FIXTURES.glob("*/0.178.0") for path in folder.glob("*.json")
    if path.name != "index.json" and path.name.split(".")[0] in PARSED_EVENTS
)


def _payload(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["payload"]


def test_the_codex_host_key_selects_the_codex_adapter():
    assert isinstance(get_adapter("codex"), CodexAdapter)


@pytest.mark.parametrize("path", PAYLOADS, ids=lambda p: f"{p.parent.parent.name}-{p.name}")
def test_each_measured_payload_parses_as_codex(path):
    payload = _payload(path)

    event = CodexAdapter().parse_event(json.dumps(payload))

    assert event.session_id == payload["session_id"]
    assert event.payload["_gaia_host"] == "codex"
    assert event.distribution.channel == "codex"
    if "tool_name" in payload:
        assert is_codex_tool(payload["tool_name"]), payload["tool_name"]


@pytest.mark.parametrize("name", ["Bash", "apply_patch", "view_image", "mcp__gaia__question", "collaborationspawn_agent",
                                  "collaborationwait_agent", "collaborationlist_agents", "request_user_input_async"])
def test_the_codex_tool_vocabulary_holds_what_0178_sends(name):
    assert is_codex_tool(name)


def test_an_unknown_tool_is_not_codex_vocabulary():
    assert not is_codex_tool("exec_command")


def test_a_patch_is_denied_until_its_targets_are_checked():
    adapter = CodexAdapter()
    event = adapter.parse_event(json.dumps({
        "hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "apply_patch", "tool_use_id": "t1",
        "tool_input": {"command": "*** Begin Patch\n*** Add File: x\n+y\n*** End Patch\n"}, "cwd": "/tmp",
    }))

    response = adapter.adapt_pre_tool_use(event)

    assert response.exit_code == 0
    assert response.output["hookSpecificOutput"] == {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": PATCH_UNGATED,
    }


def test_codex_declares_no_native_consent_prompt_and_no_input_rewrite():
    declared = CodexAdapter().capabilities()

    assert HostCapability.INTERACTIVE_CONSENT not in declared
    assert HostCapability.UPDATED_INPUT not in declared
