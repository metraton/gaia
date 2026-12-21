"""Gate 2434: Codex 0.178.0's measured spawn, start, stop and tool payloads through the launcher, isolated store."""

from __future__ import annotations

import json
import re
import subprocess
import sys

import pytest

from tests.hooks.adapters.test_codex import FIXTURES, ROOT, SESSION, codex, denied, pre_tool, run  # noqa: F401

CHILD = json.loads((FIXTURES / "SubagentStart.child.json").read_text(encoding="utf-8"))["payload"]["agent_id"]
SIBLING = "01a28629-5582-7640-a4df-f03b385b69d4"
CONTRACT = re.compile(r"(?m)^contract_id:\s+(\S+)")
SPAWN = "collaborationspawn_agent"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the POSIX launcher; Windows runs codex_launch.ps1")


def spawn(codex, agent_type: str | None = "developer", message: str = "project=none run the scripted steps") -> dict:
    tool_input = {"message": message, "task_name": "hc_child", "fork_turns": "none"}
    if agent_type:
        tool_input["agent_type"] = agent_type
    return pre_tool(codex, "main", SPAWN, tool_input)


def start(codex, child: str = CHILD, agent_type: str = "developer") -> str:
    output = run(codex, "SubagentStart", "hooks/subagent_start.py", "child", agent_id=child, agent_type=agent_type)
    assert set(output) <= {"hookSpecificOutput"}, sorted(output)
    return (output.get("hookSpecificOutput") or {}).get("additionalContext", "")


def born(codex, agent_type: str = "developer", child: str = CHILD) -> str:
    assert spawn(codex, agent_type).get("permissionDecision") != "deny"
    found = CONTRACT.search(start(codex, child, agent_type))
    assert found, "the child's start carries no contract"
    return found.group(1)


def child_call(codex, tool_input: dict | str, tool_name: str = "Bash", agent_type: str = "developer") -> dict:
    if isinstance(tool_input, str):
        tool_input = {"command": tool_input}
    output = run(codex, "PreToolUse", "hooks/pre_tool_use.py", "child", agent_id=CHILD, agent_type=agent_type,
                 tool_name=tool_name, tool_input=tool_input)
    assert set(output) <= {"hookSpecificOutput"}, sorted(output)
    return output.get("hookSpecificOutput") or {}


def gaia(codex, *args: str, thread: str = CHILD) -> subprocess.CompletedProcess:
    """The gaia CLI as a Codex shell runs it: CODEX_SESSION_ID the root session, CODEX_THREAD_ID the calling agent."""
    env = {**codex.env, "CODEX_SESSION_ID": SESSION, "CODEX_THREAD_ID": thread}
    return subprocess.run([sys.executable, str(ROOT / "bin" / "gaia"), *args], text=True, capture_output=True,
                          cwd=codex.workspace, env=env, timeout=120, check=False)


def stop(codex, child: str = CHILD, agent_type: str = "developer", **fields) -> dict:
    return run(codex, "SubagentStop", "hooks/subagent_stop.py", "child", agent_id=child, agent_type=agent_type,
               **fields)


def finalize(codex, contract: str, state: str = "BLOCKED", **envelope) -> None:
    common = ("--draft-id", contract, "--caller", CHILD)
    patch = {"agent_status": {"agent_state": state}, "conclusion": "hc scripted close", **envelope}
    for args in (("fill", *common, "--json", json.dumps(patch)), ("finalize", *common)):
        done = gaia(codex, "contract", *args)
        assert done.returncode == 0, done.stderr[-2000:]


def row(codex, contract: str) -> dict:
    sys.path.insert(0, str(ROOT))
    from gaia.store.writer import list_agent_contract_handoffs

    rows = list_agent_contract_handoffs(contract_id=contract, db_path=codex.data / "gaia.db", limit=1)
    return rows[0] if rows else {}


def test_a_spawn_whose_message_names_no_project_is_refused(codex):
    assert "names no project" in denied(spawn(codex, message="run the scripted steps"))


@pytest.mark.parametrize("agent_type", ["default", "worker", "explorer", None])
def test_a_spawn_to_a_built_in_agent_is_refused_unless_it_declares_host_native(codex, agent_type):
    name = agent_type or "default"

    assert f"Dispatch to '{name}' refused" in denied(spawn(codex, agent_type))
    assert spawn(codex, agent_type, "host_native=message answer in one line").get("permissionDecision") != "deny"


def test_a_second_spawn_of_one_agent_type_waits_until_the_first_is_claimed(codex):
    assert spawn(codex).get("permissionDecision") != "deny"
    assert "developer" in denied(spawn(codex))

    first = CONTRACT.search(start(codex))
    assert spawn(codex).get("permissionDecision") != "deny"
    second = CONTRACT.search(start(codex, SIBLING))

    assert first and second and first.group(1) != second.group(1)


@pytest.mark.parametrize("name", [SPAWN, "spawn_agent"])
def test_a_specialist_cannot_spawn(codex, name):
    born(codex)
    spawned = {"message": "project=none go", "task_name": "hc_grandchild", "agent_type": "developer"}

    assert "[CODEX_SPAWN]" in denied(child_call(codex, spawned, tool_name=name))


@pytest.mark.parametrize("name", ["send_input", "multi_agent_v1send_input", "resume_agent", "multi_agent_v1resume_agent"])
def test_a_multi_agent_v1_continuation_is_refused(codex, name):
    born(codex)

    assert "[CODEX_CONTINUE]" in denied(pre_tool(codex, "main", name, {"id": CHILD, "message": "go on"}))


def test_a_spawn_codex_never_started_stops_blocking_once_it_is_past_the_start_window(codex):
    import sqlite3

    assert spawn(codex).get("permissionDecision") != "deny"
    with sqlite3.connect(codex.data / "gaia.db") as con:
        (orphan,) = con.execute("SELECT contract_id FROM agent_contract_handoffs "
                                "WHERE agent_state = 'DISPATCHED' AND claimed_at IS NULL").fetchone()
        con.execute("UPDATE agent_contract_handoffs SET created_at = '2000-01-01T00:00:00Z' WHERE contract_id = ?",
                    (orphan,))

    assert spawn(codex).get("permissionDecision") != "deny"
    assert row(codex, orphan).get("agent_state") != "DISPATCHED"
    assert CONTRACT.search(start(codex)).group(1) != orphan


def test_the_start_binds_the_child_to_its_born_row_and_names_its_skills(codex):
    contract = born(codex)
    kernel = start(codex, SIBLING)

    assert row(codex, contract).get("harness_agent_id") == CHILD
    assert not CONTRACT.search(kernel), "a second start claimed a row nobody spawned"
    seen = run(codex, "SubagentStart", "hooks/subagent_start.py", "child", agent_id="unspawned", agent_type="developer")
    assert seen == {} or "# Your Contract" not in json.dumps(seen)


def test_the_kernel_names_every_skill_the_agent_declares(codex):
    spawn(codex)
    kernel = start(codex)

    assert "# Your skills" in kernel and "--caller " + CHILD in kernel, kernel[-1500:]
    for skill in ("agent-protocol", "security-tiers", "command-execution", "code-standards"):
        assert f"- {skill}" in kernel, skill


@pytest.mark.parametrize("agent_type", ["gaia-planner", "cloud-troubleshooter"])
def test_a_read_only_specialists_patch_is_refused_by_its_agent_type(codex, agent_type):
    patch = {"command": "*** Begin Patch\n*** Add File: notes.txt\n+ok\n*** End Patch\n"}

    assert agent_type in denied(child_call(codex, patch, "apply_patch", agent_type))
    assert child_call(codex, patch, "apply_patch").get("permissionDecision") != "deny"


def test_continuing_a_closed_child_continues_its_contract(codex):
    contract = born(codex)
    finalize(codex, contract)
    assert stop(codex).get("decision") != "block"

    follow = pre_tool(codex, "main", "collaborationfollowup_task", {"target": "/root/hc_child", "message": "go on"})
    resumed = child_call(codex, "echo hc_continued")

    assert follow.get("permissionDecision") != "deny"
    assert "# Your Contract (resumed)" in resumed.get("additionalContext", "") and contract in resumed["additionalContext"]
    assert spawn(codex).get("permissionDecision") != "deny", "the continuation left an unclaimed row behind"


def test_a_child_compaction_hands_its_kernel_back_on_its_next_tool_call(codex):
    contract = born(codex)
    assert child_call(codex, "echo before").get("additionalContext", "").count("# Your Contract") == 0

    run(codex, "PreCompact", "hooks/pre_compact.py", "child", agent_id=CHILD, agent_type="developer")
    after = child_call(codex, "echo after").get("additionalContext", "")

    assert f"contract_id: {contract}" in after and "# Your skills" in after, after[:1500]
    assert "# Your Contract" not in child_call(codex, "echo again").get("additionalContext", "")


def test_an_invalid_close_is_returned_for_repair_a_bounded_number_of_times_and_never_completes(codex):
    from modules.agents.rejection_circuit import max_rejections

    contract = born(codex)
    held = [stop(codex, stop_hook_active=n > 0) for n in range(max_rejections() - 1)]

    assert held
    for output in held:
        assert set(output) == {"decision", "reason"} and output["decision"] == "block", output
        assert "CONTRACT REJECTED" in output["reason"] and contract in output["reason"]
    assert stop(codex, stop_hook_active=True).get("decision") != "block"
    assert row(codex, contract).get("agent_state") != "COMPLETE"


def test_a_valid_close_stores_its_proposals(codex):
    from gaia.store.proposals import list_proposals

    contract = born(codex)
    proposal = {"operation": "create", "create": {"slug": "fact_hc_codex_close", "type": "project", "kind": "fact",
                                                  "description": "hc close proposal", "body": "hc body"}}
    finalize(codex, contract, memory_delta={"version": 1, "proposals": [proposal]})

    assert stop(codex) == {}
    assert row(codex, contract).get("agent_state") == "BLOCKED"
    assert list_proposals(contract_id=contract, db_path=codex.data / "gaia.db")


def test_the_orchestrator_reads_the_close_on_its_next_wait_agent_once(codex):
    contract = born(codex)
    finalize(codex, contract)
    stop(codex)
    wait = {"tool_name": "collaborationwait_agent", "tool_input": {"timeout_ms": 10000},
            "tool_response": '{"message":"Wait completed.","timed_out":false}'}

    first = run(codex, "PostToolUse", "hooks/post_tool_use.py", "main", **wait)
    again = run(codex, "PostToolUse", "hooks/post_tool_use.py", "main", **wait)

    line = (first.get("hookSpecificOutput") or {}).get("additionalContext", "")
    assert "closed BLOCKED" in line and "hc scripted close" in line, first
    assert "closed BLOCKED" not in json.dumps(again)


def test_a_gaia_write_is_checked_against_the_codex_thread_that_runs_it(codex):
    contract = born(codex)
    value = ("agent_status.agent_state", '"BLOCKED"')

    other = gaia(codex, "contract", "set", "--draft-id", contract, *value, "--caller", SIBLING)
    unnamed = gaia(codex, "contract", "set", *value)
    as_main = gaia(codex, "contract", "set", "--draft-id", contract, *value, "--caller", "main")
    own = gaia(codex, "contract", "set", "--draft-id", contract, *value, "--caller", CHILD)

    assert other.returncode != 0 and "names another turn" in other.stderr, other.stderr
    assert unnamed.returncode != 0 and "names no caller" in unnamed.stderr, unnamed.stderr
    assert as_main.returncode != 0 and "names the main session" in as_main.stderr, as_main.stderr
    assert own.returncode == 0, own.stderr


def test_a_childs_memory_write_is_refused(codex):
    born(codex)
    command = f"gaia memory add --type project --kind fact --slug fact_hc --description d --body b --caller {CHILD}"

    assert "memory" in denied(child_call(codex, command)).lower()
    done = gaia(codex, "memory", "add", "--type", "project", "--kind", "fact", "--slug", "fact_hc",
                "--description", "d", "--body", "b", "--caller", CHILD)
    assert done.returncode != 0 and "fact_hc" not in gaia(codex, "memory", "list", "--caller", "main",
                                                           thread=SESSION).stdout
