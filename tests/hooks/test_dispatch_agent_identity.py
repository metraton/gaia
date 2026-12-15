#!/usr/bin/env python3
"""A subagent's identity reaches the gaia CLI as its --caller, never as an export the hook writes into its command."""

import sys
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent.parent / "hooks"
PLUGIN_ROOT = Path(__file__).resolve().parent.parent.parent
for _p in [str(HOOKS_DIR), str(PLUGIN_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pytest

from adapters.claude_code import ClaudeCodeAdapter
from modules.security import gaia_cli_only_guard

TURN = "a1b2c3d0f1e2d3c4b"


@pytest.fixture
def adapter(monkeypatch):
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    monkeypatch.setattr(gaia_cli_only_guard, "is_trusted_gaia_binary", lambda _: True)
    return ClaudeCodeAdapter()


def _hook_specific(response) -> dict:
    output = response.output if isinstance(response.output, dict) else {}
    return output.get("hookSpecificOutput", {})


def _denied(response) -> bool:
    return response.exit_code == 2 or _hook_specific(response).get("permissionDecision") == "deny"


@pytest.mark.parametrize("hook_data,command", [
    ({"session_id": "sess-1", "agent_id": TURN, "agent_type": "developer"}, "git status"),
    ({"session_id": "sess-3"}, "gaia brief list"),
], ids=["subagent", "main-session"])
def test_a_shell_call_carries_no_identity_export(adapter, hook_data, command):
    response = adapter._adapt_bash("Bash", {"command": command}, hook_data=hook_data)
    assert not _denied(response)
    assert "updatedInput" not in _hook_specific(response)
    assert "GAIA_DISPATCH" not in str(response.output)


def test_subagent_gaia_write_must_name_its_own_turn(adapter):
    """The turn is the payload's agent_id; a write naming none is denied, a write naming it runs as written."""
    hook_data = {"session_id": "sess-4", "agent_id": TURN, "agent_type": "developer"}
    unnamed = "gaia evidence add --brief b --ac AC-1"

    denied = adapter._adapt_bash("Bash", {"command": unnamed}, hook_data=hook_data)
    assert _denied(denied)
    assert "updatedInput" not in _hook_specific(denied)

    named = f"gaia evidence add --brief b --ac AC-1 --caller {TURN}"
    allowed = adapter._adapt_bash("Bash", {"command": named}, hook_data=hook_data)
    assert not _denied(allowed)
    assert "updatedInput" not in _hook_specific(allowed)
