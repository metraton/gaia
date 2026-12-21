"""Gaia's verdict comes before every OpenCode 2 tool call, through the bridge in process."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.opencode.test_v2_consent_identity import _bind, _claim
from tests.opencode.test_v2_dispatch import CHILD, MAIN, ORCHESTRATOR, _bridge, isolated  # noqa: F401

_ROOT = Path(__file__).resolve().parents[2]
_GAIA = _ROOT / "bin" / "gaia"


def _main_claim(role: str = ORCHESTRATOR) -> dict:
    claim = _bridge({"event": "identity.attest", "sessionID": MAIN, "role": role, "issuer": "opencode-runtime"})
    return {"role": role, "capabilities": [], "issuer": "opencode-runtime", "attestation": claim["attestation"], "verified": True}


def _main_call(tool: str, tool_input: dict, *, role: str = ORCHESTRATOR, codemode: bool = False) -> dict:
    import bridge

    return bridge.handle({
        "event": "tool.execute.before", "tool": tool, "sessionID": MAIN, "id": f"main-{tool}", "agent": role,
        "input": tool_input, "roleContext": _main_claim(role), "codemode": codemode, "cwd": str(_ROOT),
    }, shell_env_transport=True)


def _child_call(tool: str, tool_input: dict, *, codemode: bool = False) -> dict:
    import bridge

    return bridge.handle({
        "event": "tool.execute.before", "tool": tool, "sessionID": CHILD, "id": f"child-{tool}", "agent": "developer",
        "agentID": CHILD, "input": tool_input, "roleContext": _claim(CHILD), "codemode": codemode,
        "rootSessionID": MAIN, "cwd": str(_ROOT),
    }, shell_env_transport=True)


@pytest.mark.parametrize("tool, tool_input, codemode", [
    ("opencode_worktree_remove", {"directory": "/tmp/wt"}, False),
    ("execute", {"code": "await tools.opencode.worktree_remove({})"}, False),
    ("tools.opencode.worktree_remove", {"directory": "/tmp/wt"}, True),
    ("github_create_issue", {"title": "x"}, False),
])
def test_a_tool_id_gaia_does_not_name_is_refused(isolated, tool, tool_input, codemode):
    _bind(CHILD, "dispatch-1")
    refused = _child_call(tool, tool_input, codemode=codemode)
    assert refused["action"] == "deny"
    assert refused["reason"].startswith("[UNGATED_TOOL]") and repr(tool) in refused["reason"]


@pytest.mark.parametrize("tool, tool_input", [
    ("read", {"path": "~/.ssh/id_rsa"}),
    ("glob", {"pattern": "*", "path": "~/.ssh"}),
    ("grep", {"pattern": "KEY", "path": "~/.ssh"}),
])
def test_a_secret_path_is_refused_on_read_glob_and_grep(isolated, tool, tool_input):
    _bind(CHILD, "dispatch-1")
    assert _child_call(tool, tool_input)["action"] == "deny"
    assert _child_call(tool, tool_input, codemode=True)["action"] == "deny", "a code-mode call is judged as itself"


@pytest.mark.parametrize("target", ["opencode.json", ".opencode/plugins/rogue/index.ts"])
def test_the_hosts_registration_cannot_be_written_by_patch_or_shell(isolated, target):
    _bind(CHILD, "dispatch-1")
    path = str(Path.cwd() / target)
    patch = {"patchText": f"*** Begin Patch\n*** Add File: {path}\n+{{}}\n*** End Patch"}
    assert _child_call("patch", patch)["action"] == "deny"
    assert _main_call("patch", patch)["action"] == "deny"
    shell = _child_call("shell", {"command": f"cp /dev/null {path}"})
    assert shell["action"] == "deny" and not shell.get("approval_id"), "a shell write to the registration is categorical"


_REGISTRATION = ["opencode.json", ".opencode/plugins/rogue/index.ts", "node_modules/@jaguilar87/gaia/opencode/index.ts"]


@pytest.mark.parametrize("target", _REGISTRATION)
@pytest.mark.parametrize("tool, tool_input", [
    ("write", {"content": "{}"}),
    ("edit", {"oldString": "{", "newString": "{}"}),
])
def test_the_hosts_registration_cannot_be_written_by_its_file_tools(isolated, target, tool, tool_input):
    _bind(CHILD, "dispatch-1")
    call = {**tool_input, "path": str(Path.cwd() / target)}
    assert _child_call(tool, call)["action"] == "deny"
    assert _main_call(tool, call)["action"] == "deny"


@pytest.mark.parametrize("tool, tool_input", [("write", {"content": "{}"}), ("edit", {"oldString": "a", "newString": "b"})])
def test_a_file_tool_call_naming_no_path_is_refused(isolated, tool, tool_input):
    _bind(CHILD, "dispatch-1")
    assert _child_call(tool, tool_input)["action"] == "deny"


def test_an_ordinary_file_and_the_web_tools_pass(isolated):
    _bind(CHILD, "dispatch-1")
    patch = {"patchText": f"*** Begin Patch\n*** Add File: {Path.cwd() / 'notes.txt'}\n+hi\n*** End Patch"}
    assert _child_call("patch", patch)["action"] == "allow"
    assert _child_call("write", {"path": str(Path.cwd() / "notes.txt"), "content": "hi"})["action"] == "allow"
    assert _child_call("webfetch", {"url": "https://opencode.ai/docs"})["action"] == "allow"
    assert _child_call("websearch", {"query": "opencode"})["action"] == "allow"


def test_a_main_session_t3_is_denied_with_its_caller_main_request_line(isolated):
    refused = _main_call("shell", {"command": f"{_GAIA} memory declare --binary ghq --effect read --caller main"})
    assert refused["action"] == "deny" and refused.get("approval_id"), refused
    assert "--caller main" in refused["reason"]


def test_the_orchestrator_cannot_chain_a_mutation_behind_a_gaia_call(isolated):
    refused = _main_call("shell", {"command": f"{_GAIA} memory list; rm -rf /tmp/gaia-chain-probe"})
    assert refused["action"] == "deny"
