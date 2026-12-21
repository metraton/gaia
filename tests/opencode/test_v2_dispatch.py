"""A subagent dispatch on OpenCode 2, through the bridge in process: gated and sent as written, bound to its child, born with its kernel, closed, repaired and resumed."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import copy_bootstrapped_db

_ROOT = Path(__file__).resolve().parents[2]
for _path in (str(_ROOT), str(_ROOT / "hooks"), str(_ROOT / "opencode")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

MAIN = "ses_d7b379a37ffe6DmOX1AlC5nRnH"
CHILD = "ses_d7b3786ceffeOzWDRUJBEaYr6j"
OTHER_CHILD = "ses_d7b377a08ffeopkTCGY5hV0el6"
ORCHESTRATOR = "gaia-orchestrator"
CONTRACT_ID = re.compile(r"contract_id:\s+(\S+)")


@pytest.fixture
def isolated(tmp_path, monkeypatch, bootstrapped_db_template):
    data = tmp_path / "data"
    db = copy_bootstrapped_db(bootstrapped_db_template, data / "gaia.db")
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GAIA_DATA_DIR", str(data))
    monkeypatch.setenv("GAIA_DB", str(db))
    monkeypatch.setenv("GAIA_HOST", "opencode")
    monkeypatch.setenv("GAIA_OPENCODE_ATTESTATION_DIR", str(tmp_path / "ledger"))
    for name in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "GAIA_HOST_SESSION_ID",
                 "GAIA_DISPATCH_AGENT", "GAIA_DISPATCH_TURN"):
        monkeypatch.delenv(name, raising=False)
    # Hook state is keyed by these fixed session and call ids under the first .claude above the cwd; without
    # one here that is the user's ~/.claude whenever TMPDIR lives under HOME, shared by every xdist worker.
    (tmp_path / ".claude").mkdir()
    monkeypatch.chdir(tmp_path)
    from modules.core.paths import clear_path_cache, find_claude_dir

    clear_path_cache()
    assert find_claude_dir() == tmp_path / ".claude"
    return db


def _bridge(event: dict) -> dict:
    import bridge

    return bridge.handle(event)


def _recorded_subagent_call() -> dict:
    for line in (_ROOT / "tests" / "opencode" / "fixtures" / "v2-2.6.1" / "run6-depth2-idle.jsonl").read_text().splitlines():
        record = json.loads(line)
        if record.get("kind") == "tool.execute.before" and record.get("tool") == "subagent":
            return {"sessionID": record["sessionID"], "id": record["id"], "input": json.loads(record["input"])}
    raise AssertionError("run6 holds no subagent call")


def _dispatch(call_id: str, prompt: str, *, agent: str = "developer", resumes: str | None = None) -> dict:
    """The plugin's gate for a main session's subagent call: attest the caller, then the verdict."""
    claim = _bridge({"event": "identity.attest", "sessionID": MAIN, "role": ORCHESTRATOR, "issuer": "opencode-runtime"})
    tool_input = {"agent": agent, "description": "d", "prompt": prompt, **({"sessionID": resumes} if resumes else {})}
    return _bridge({
        "event": "tool.execute.before", "tool": "subagent", "sessionID": MAIN, "id": call_id, "input": tool_input,
        "agent": ORCHESTRATOR, "cwd": str(_ROOT),
        "roleContext": {"role": ORCHESTRATOR, "capabilities": [], "issuer": "opencode-runtime",
                        "attestation": claim["attestation"], "verified": True},
    })


def _start(call_id: str, agent: str = "developer", child: str = CHILD) -> str | None:
    return _bridge({"event": "subagent.start", "sessionID": child, "callID": call_id, "agent": agent}).get("additional_context")


def _child_call(tool: str, tool_input: dict, output: str = "ok", exit_code: int = 0) -> dict:
    return _bridge({
        "event": "tool.execute.after", "sessionID": CHILD, "tool": tool, "id": f"call-{tool}-{len(output)}",
        "input": tool_input, "result": {"output": output, "exitCode": exit_code}, "agent": "developer", "agentID": CHILD,
    })


def _launched(call_id: str) -> dict:
    return _bridge({
        "event": "tool.execute.after", "sessionID": MAIN, "tool": "subagent", "id": call_id,
        "input": {"agent": "developer", "prompt": "p"},
        "result": {"output": f"The subagent is working in the background (sessionID: {CHILD}).",
                   "metadata": {"sessionID": CHILD, "status": "running"}},
    })


def _idle() -> dict:
    return _bridge({"event": "session.idle", "sessionID": CHILD, "agent": "developer"})


def _contract(contract_id: str, *args: str) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if key not in ("GAIA_DISPATCH_AGENT", "GAIA_DISPATCH_TURN")}
    return subprocess.run(
        [sys.executable, str(_ROOT / "bin" / "cli" / "contract.py"), *args, "--draft-id", contract_id],
        capture_output=True, text=True, env=env, timeout=60,
    )


def _finalize(contract_id: str) -> dict:
    envelope = {
        "agent_status": {"agent_state": "BLOCKED", "pending_steps": [], "next_action": "orchestrator decides"},
        "evidence_report": {"key_outputs": ["probe ran"], "open_gaps": ["nothing to verify here"]},
        "conclusion": "Blocked by design: the test closes the turn.",
    }
    filled = _contract(contract_id, "fill", "--json", json.dumps(envelope))
    assert filled.returncode == 0, filled.stderr
    done = _contract(contract_id, "finalize")
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(_contract(contract_id, "view").stdout)["envelope"]


def test_a_dispatch_is_gated_and_goes_out_as_written(isolated):
    call = _recorded_subagent_call()
    unattested = _bridge({"event": "tool.execute.before", "tool": "subagent", "sessionID": call["sessionID"],
                          "id": call["id"], "input": call["input"], "cwd": str(_ROOT)})
    allowed = _dispatch("call-1", "project=none run the probe")

    assert unattested["action"] == "deny"
    assert unattested["reason"] == "ordinary OpenCode agents cannot issue control-plane dispatches"
    assert allowed["action"] == "allow" and "updated_input" not in allowed


def test_the_child_is_born_with_its_kernel_once_and_bound_to_its_session(isolated):
    from gaia.store.writer import find_dispatch_row_by_harness_agent_id

    _dispatch("call-1", "project=none run the probe")
    kernel, again = _start("call-1"), _start("call-1")

    assert kernel.count("# Your Contract") == 1
    for block in ("# Your CLI", "# Your skills", "# Closing this turn"):
        assert block in kernel
    assert f"--caller {CHILD}" in kernel
    assert again is None
    row = find_dispatch_row_by_harness_agent_id(CHILD)
    assert row["contract_id"] == CONTRACT_ID.search(kernel).group(1)
    assert row["claimed_at"]


def test_a_prompt_echoing_a_kernel_births_a_row_whose_kernel_holds_one_contract(isolated):
    _dispatch("call-1", "project=none run the probe")
    echoed = _start("call-1")

    _dispatch("call-2", f"{echoed}\n\nproject=none run the probe again")
    kernel = _start("call-2", child=OTHER_CHILD)

    assert kernel.count("# Your Contract") == 1
    assert kernel.count("# Closing this turn") == 1


def test_the_parent_reads_the_launch_line_then_the_state_line_with_the_conclusion(isolated):
    _dispatch("call-1", "project=none run the probe")
    contract_id = CONTRACT_ID.search(_start("call-1")).group(1)

    launch = _launched("call-1")["additional_context"]
    _finalize(contract_id)
    closed = _idle()

    assert launch.startswith(f"{CHILD}: launched, not finalized yet")
    assert closed["contract_valid"] is True
    assert closed["parent_line"].startswith(f"{CHILD}: state=BLOCKED")
    assert "conclusion: Blocked by design: the test closes the turn." in closed["parent_line"]


def test_a_close_without_a_finalized_contract_returns_the_repair_prompt_and_keeps_the_row_open(isolated):
    from gaia.store.writer import find_dispatch_row_by_harness_agent_id

    _dispatch("call-1", "project=none run the probe")
    contract_id = CONTRACT_ID.search(_start("call-1")).group(1)

    rejected = _idle()

    assert rejected["contract_valid"] is False
    assert f"gaia contract finalize --draft-id {contract_id}" in rejected["repair_prompt"]
    assert "parent_line" not in rejected
    assert find_dispatch_row_by_harness_agent_id(CHILD)["agent_state"] in ("DISPATCHED", "IN_PROGRESS")


def test_a_resumed_child_continues_on_a_new_contract_carrying_its_agent_name(isolated):
    from gaia.store.writer import BIRTH_AGENT_NAME_KEY, find_dispatch_row_by_harness_agent_id

    _dispatch("call-1", "project=none run the probe")
    first = CONTRACT_ID.search(_start("call-1")).group(1)
    _finalize(first)
    _idle()

    assert _dispatch("call-2", "project=none continue the probe", resumes=CHILD)["action"] == "allow"
    second_kernel = _start("call-2")
    second = CONTRACT_ID.search(second_kernel).group(1)
    row = find_dispatch_row_by_harness_agent_id(CHILD)

    assert second != first
    assert row["contract_id"] == second
    assert json.loads(row["raw_handoff_json"])[BIRTH_AGENT_NAME_KEY] == "developer"
    assert row["continues_handoff_id"]


def test_the_ceiling_notice_and_the_recorded_calls_reach_the_child_and_its_finalized_contract(isolated):
    _dispatch("call-1", "project=none ceiling=5 run the probe")
    contract_id = CONTRACT_ID.search(_start("call-1")).group(1)

    notes = [
        _child_call("shell", {"command": "git status"}, "clean"),
        _child_call("read", {"path": "/repo/a.py"}, "body"),
        _child_call("grep", {"pattern": "def ", "path": "/repo/gaia"}, "x"),
        _child_call("shell", {"command": "ls /repo"}, "a.py", 0),
    ]
    report = _finalize(contract_id)["evidence_report"]

    assert [bool(note.get("additional_context")) for note in notes] == [False, False, False, True]
    assert "Tool-call ceiling: this is call 4 of 5" in notes[3]["additional_context"]
    assert report["commands_run"][:2] == ["git status (exit 0)", "ls /repo (exit 0)"]
    assert report["files_checked"][:2] == ["/repo/a.py", "/repo/gaia"]


def test_a_forked_session_gets_the_resume_point_of_its_source_and_no_second_birth(isolated):
    first = _bridge({"event": "chat.prompt", "sessionID": MAIN, "main": True, "server": "s1"})
    fork = _bridge({"event": "chat.prompt", "sessionID": "ses_fork", "main": True, "server": "s1", "forkedFrom": MAIN})
    again = _bridge({"event": "chat.prompt", "sessionID": "ses_fork", "main": True, "server": "s1", "forkedFrom": MAIN})

    assert "# Gaia session context (source: startup)" in first["birth"]
    assert "# Gaia session context" not in fork.get("birth", "")
    assert fork.get("birth", "").startswith("## Resume point") or "birth" not in fork
    assert "birth" not in again
