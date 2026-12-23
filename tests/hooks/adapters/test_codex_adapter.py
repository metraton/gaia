"""The registry's Codex adapter parses every measured Codex 0.178.0 payload, knows the tool names it carries, and reads every target of a patch."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "hooks") not in sys.path:
    sys.path.insert(0, str(ROOT / "hooks"))

from adapters.codex import CodexAdapter, is_codex_tool, patch_targets, reads_stdin  # noqa: E402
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


def test_a_patch_names_every_file_it_adds_updates_deletes_or_moves_to():
    body = ("*** Begin Patch\n*** Add File: a.txt\n+y\n*** Update File: src/b.py\n*** Move to: src/c.py\n@@\n-x\n+z\n"
            "*** Delete File: d.md\n*** End Patch\n")

    assert patch_targets(body, "/ws") == ["/ws/a.txt", "/ws/src/b.py", "/ws/src/c.py", "/ws/d.md"]
    assert patch_targets("*** Begin Patch\n*** Add File: /abs/e\n+y\n*** End Patch\n", "/ws") == ["/abs/e"]


@pytest.mark.parametrize("command", ["python3", "bash", "sh -s", "node", "echo a && sh", "python3 -i"])
def test_a_shell_or_interpreter_left_reading_stdin_is_named(command):
    assert reads_stdin(command)


@pytest.mark.parametrize("command", ["python3 -c 'print(1)'", "python3 x.py", "bash < s.sh", "cat x | python3",
                                     "python3 - <<'EOF'\nprint(1)\nEOF", "ls -la", "node --version", "sh -c 'ls'"])
def test_a_named_or_fed_program_is_not_left_reading_stdin(command):
    assert not reads_stdin(command)


@pytest.mark.parametrize("text", ["b07\n", "Exit code: 1\nboom\n", ""])
def test_a_shell_result_keeps_its_text_and_reads_no_exit_status_from_it(text):
    raw = {**_payload(FIXTURES / "linux" / "0.178.0" / "PostToolUse.main.json"), "tool_response": text}

    result = CodexAdapter().parse_post_tool_use(raw)

    assert (result.output, result.exit_code, result.ran) == (text, None, True)


def test_codex_declares_no_native_consent_prompt_and_no_input_rewrite():
    declared = CodexAdapter().capabilities()

    assert HostCapability.INTERACTIVE_CONSENT not in declared
    assert HostCapability.UPDATED_INPUT not in declared
