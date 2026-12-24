"""OpenCode 2's main session through the bridge in process: its birth once, once after a compaction, a reopen only its resume point."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from tests.conftest import copy_bootstrapped_db

_ROOT = Path(__file__).resolve().parents[2]
for _path in (str(_ROOT), str(_ROOT / "hooks"), str(_ROOT / "opencode")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

MAIN = "ses_d7b38a9f2ffeq7DaWL07XAMQad"
SERVER = "server-run-1"
BIRTH_HEADING = "# Gaia session context (source: {})"


@pytest.fixture
def isolated(tmp_path, monkeypatch, bootstrapped_db_template):
    data = tmp_path / "data"
    db = copy_bootstrapped_db(bootstrapped_db_template, data / "gaia.db")
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GAIA_DATA_DIR", str(data))
    monkeypatch.setenv("GAIA_DB", str(db))
    monkeypatch.setenv("GAIA_HOST", "opencode")
    monkeypatch.chdir(tmp_path)
    return db


def _prompt(server: str = SERVER) -> dict:
    import bridge

    return bridge.handle({"event": "chat.prompt", "sessionID": MAIN, "main": True, "server": server})


def test_the_first_message_carries_the_birth_with_the_cli_line_and_the_second_none(isolated):
    first, second = _prompt(), _prompt()

    birth = first["birth"]
    assert birth.count(BIRTH_HEADING.format("startup")) == 1
    assert birth.count("\n## Environment\n") == 1
    assert "\ncli=" in birth and f"session={MAIN}" in birth
    assert "birth" not in second


def test_the_birth_carries_the_install_notices(isolated, monkeypatch):
    monkeypatch.setattr(
        "modules.session.session_lifecycle._install_integrity_notice", lambda: "opencode.json agent map changed",
    )

    assert "## Install integrity\nopencode.json agent map changed" in _prompt()["birth"]


def test_a_message_after_a_compaction_carries_the_environment_and_resume_point_once(isolated):
    import bridge

    _prompt()
    steering = bridge.handle({"event": "session.compacting", "sessionID": MAIN, "main": True})
    after, next_one = _prompt(), _prompt()

    assert "## Backed changes not yet stored" in steering["updated_input"]["context"][0]
    birth = after["birth"]
    assert birth.count(BIRTH_HEADING.format("compact")) == 1
    assert birth.count("\n## Environment\n") == 1
    assert birth.count("## Resume point") == 1
    assert "After this compaction: store in silence" in birth
    assert "birth" not in next_one


def test_a_specialist_compacted_mid_turn_is_told_to_keep_its_contract_id(monkeypatch):
    from adapters.opencode import OpenCodeAdapter

    contract = "a0123456789abcdef.beefcafe0123"
    row = {"contract_id": contract, "agent_id": "a0123456789abcdef", "dispatch_prompt": "do the thing",
           "kernel_sections": json.dumps({"role": "primary"}), "claimed_at": "2026-12-19T00:00:00Z"}
    monkeypatch.setattr("gaia.store.writer.find_dispatch_row_by_harness_agent_id", lambda session_id, **_kw: row)
    event = OpenCodeAdapter().parse_event(json.dumps(
        {"event": "session.compacting", "sessionID": "ses-child", "main": False, "agent": "developer"},
    ))

    kernel, brief = OpenCodeAdapter().adapt_pre_compact(event).output["updated_input"]["context"]

    assert kernel.startswith("# Your Contract")
    assert brief.startswith("# Compaction Instructions")
    assert f"Begin with this line verbatim: contract_id: {contract}\n" in brief
    assert f"--draft-id {contract}" in brief


def test_a_session_reopened_on_a_new_server_gets_only_its_resume_point_once(isolated):
    _prompt()
    reopened, again = _prompt("server-run-2"), _prompt("server-run-2")

    assert reopened["birth"].startswith("## Resume point")
    assert "# Gaia session context" not in reopened["birth"]
    assert "birth" not in again


def test_a_removed_session_leaves_no_birth_cursor(isolated):
    import bridge
    from adapters.opencode_birth import _path

    _prompt()
    assert _path(MAIN).exists()
    bridge.handle({"event": "session.deleted", "sessionID": MAIN})

    assert not _path(MAIN).exists()


def test_a_message_not_marked_main_never_carries_a_birth(isolated):
    import bridge

    assert "birth" not in bridge.handle({"event": "chat.prompt", "sessionID": MAIN})


def _recorded_call(fixture: str, tool: str) -> dict:
    for line in (_ROOT / "tests" / "opencode" / "fixtures" / "v2-2.6.1" / fixture).read_text().splitlines():
        record = json.loads(line)
        if record.get("kind") == "tool.execute.before" and record.get("tool") == tool:
            raw_input = record["input"]
            return {"event": "tool.execute.before", "sessionID": record["sessionID"], "tool": tool,
                    "id": record["id"], "input": json.loads(raw_input) if isinstance(raw_input, str) else raw_input}
    raise AssertionError(f"no {tool} call in {fixture}")


def test_the_adapter_reads_v2_tool_ids_and_input_keys():
    from adapters.opencode import OpenCodeAdapter

    adapter = OpenCodeAdapter()

    def policy(event: dict) -> tuple:
        payload = adapter.build_policy_payload(adapter.parse_event(json.dumps(event)))
        return payload["tool_name"], payload["tool_input"], payload["tool_use_id"]

    shell = _recorded_call("run3-shell.jsonl", "shell")
    subagent = _recorded_call("run6-depth2-idle.jsonl", "subagent")
    patch = {"event": "tool.execute.before", "sessionID": MAIN, "tool": "patch", "id": "call-p",
             "input": {"patchText": "*** Begin Patch\n*** Add File: a.txt\n+x\n*** End Patch"}}
    read = {"event": "tool.execute.before", "sessionID": MAIN, "tool": "read", "id": "call-r", "input": {"path": "/w/a.txt"}}
    skill = {"event": "tool.execute.after", "sessionID": MAIN, "tool": "skill", "id": "call-s", "input": {"id": "memory"}}
    edit = {"event": "tool.execute.before", "sessionID": MAIN, "tool": "edit", "id": "call-e", "input": {"filePath": "/w/a"}}
    question = {"event": "tool.execute.before", "sessionID": MAIN, "tool": "question", "id": "call-q", "input": {}}

    assert policy(shell)[0] == "Bash" and policy(shell)[1]["command"] == shell["input"]["command"]
    assert policy(shell)[2] == shell["id"]
    name, task_input, _ = policy(subagent)
    assert name == "Task" and task_input["subagent_type"] == subagent["input"]["agent"]
    assert adapter.parse_event(json.dumps(patch)).payload["tool_name"] == "apply_patch"
    assert policy(patch)[0] == "Edit"
    assert policy(read)[:2] == ("Read", {"path": "/w/a.txt", "filePath": "/w/a.txt", "file_path": "/w/a.txt"})
    assert policy(skill)[1]["name"] == "memory"
    assert policy(edit)[0] == "Edit" and policy(question)[0] == "AskUserQuestion"


def test_a_subagent_continue_names_the_child_session_as_the_resumed_task():
    from adapters.opencode import OpenCodeAdapter

    event = {"event": "tool.execute.before", "sessionID": MAIN, "tool": "subagent", "id": "call-c",
             "input": {"agent": "developer", "description": "d", "prompt": "p", "sessionID": "ses-child"}}

    payload = OpenCodeAdapter().parse_event(json.dumps(event)).payload

    assert payload["tool_name"] == "task" and payload["tool_input"]["task_id"] == "ses-child"
