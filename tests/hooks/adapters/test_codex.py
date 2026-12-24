"""What PreToolUse hands Codex 0.178.0 when its launcher and floor run the hook on the measured payloads, in an isolated store."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "codex" / "linux" / "0.178.0"
LAUNCHER = ROOT / "hooks" / "codex_launch.sh"
RUNTIME = [os.path.realpath(sys.executable), str(ROOT / "tests" / "fixtures" / "timeout_without_deadline")]
SESSION = "01a28629-54ec-7032-b8fc-db35adf3df79"
IDENTITY_HEADING = "# Your identity: gaia-orchestrator"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the POSIX launcher; Windows runs codex_launch.ps1")


@pytest.fixture
def codex(tmp_path):
    """A folder, a home and a Gaia data dir of their own, with the session started through the launcher."""
    workspace, home, data = tmp_path / "ws", tmp_path / "home", tmp_path / "data"
    workspace.mkdir()
    home.mkdir()
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("GAIA_", "CLAUDE", "CODEX", "OPENCODE"))}
    env.update(HOME=str(home), GAIA_DATA_DIR=str(data), GAIA_DB=str(data / "gaia.db"), PYTHONDONTWRITEBYTECODE="1")
    found = SimpleNamespace(workspace=workspace, home=home, data=data, env=env)
    run(found, "SessionStart", "hooks/session_start.py", "main", source="startup")
    return found


def run(codex, event: str, entry: str, actor: str, **fields) -> dict:
    payload = {**json.loads((FIXTURES / f"{event}.{actor}.json").read_text(encoding="utf-8"))["payload"],
               "cwd": str(codex.workspace), "session_id": SESSION, **fields}
    done = subprocess.run(["sh", str(LAUNCHER), event, entry, *RUNTIME], input=json.dumps(payload), text=True,
                          capture_output=True, cwd=codex.workspace, env=codex.env, timeout=120, check=False)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout) if done.stdout.strip() else {}


def pre_tool(codex, actor: str, tool_name: str, tool_input: dict) -> dict:
    output = run(codex, "PreToolUse", "hooks/pre_tool_use.py", actor, tool_name=tool_name, tool_input=tool_input)
    specific = output.get("hookSpecificOutput") or {}
    assert set(output) <= {"hookSpecificOutput"}, sorted(output)
    assert "updatedInput" not in specific and specific.get("permissionDecision") in (None, "allow", "deny"), specific
    return specific


def patch(*lines: str) -> dict:
    return {"command": "\n".join(("*** Begin Patch", *lines, "*** End Patch", ""))}


def denied(specific: dict) -> str:
    assert specific.get("permissionDecision") == "deny", specific
    return specific["permissionDecisionReason"]


def context(output: dict) -> str:
    return (output.get("hookSpecificOutput") or {}).get("additionalContext", "")


def headings(text: str, heading: str) -> int:
    return len(re.findall(rf"(?m)^{re.escape(heading)}$", text))


def test_the_main_sessions_birth_names_codex_gaia_its_cli_and_the_orchestrator(codex):
    birth = context(run(codex, "SessionStart", "hooks/session_start.py", "main", source="startup"))

    assert re.search(r"(?m)\bhost=codex\b", birth) and re.search(r"(?m)\bgaia=\S", birth), birth[:2000]
    cli = re.search(r"(?m)^cli=(\S+)", birth)
    assert cli and Path(cli.group(1)).is_absolute(), cli
    assert headings(birth, IDENTITY_HEADING) == 1 and "## Who I am" in birth


def test_a_child_is_born_without_the_orchestrators_identity(codex):
    born = context(run(codex, "SubagentStart", "hooks/subagent_start.py", "child"))

    assert IDENTITY_HEADING not in born and "Who I am\n\nI hold the conversation" not in born


def test_the_compact_birth_carries_the_resume_point_and_the_identity_once(codex):
    birth = context(run(codex, "SessionStart", "hooks/session_start.py", "main", source="compact"))

    assert headings(birth, "## Resume point") == 1, birth[-3000:]
    assert headings(birth, IDENTITY_HEADING) == 1 and headings(birth, "## Environment") == 1


def test_a_compaction_brackets_the_session_and_its_birth_renders_the_ledger_written_before_it(codex):
    marker = codex.data / "session" / "active" / f"{SESSION}.compacting"

    assert run(codex, "PreCompact", "hooks/pre_compact.py", "main") == {}
    assert marker.exists() and list((codex.data / "session_ledger").glob("*.json"))
    birth = context(run(codex, "SessionStart", "hooks/session_start.py", "main", source="compact"))
    assert run(codex, "PostCompact", "hooks/post_compact.py", "main") == {}

    assert not marker.exists()
    assert headings(birth, "## Resume point") == 1 and f"session={SESSION} compactions=1" in birth, birth[-2500:]


def test_a_childs_shell_call_is_audited_without_an_exit_status_codex_never_sent(codex):
    call = {"tool_name": "Bash", "tool_input": {"command": "echo d08_child_A"}, "tool_use_id": "exec-a01"}
    run(codex, "PreToolUse", "hooks/pre_tool_use.py", "child", **call)
    run(codex, "PostToolUse", "hooks/post_tool_use.py", "child", **call)

    records = [json.loads(line) for log in (codex.data / "logs").glob("audit-*.jsonl")
               for line in log.read_text(encoding="utf-8").splitlines()]
    audited = [record for record in records if record.get("command") == "echo d08_child_A"]
    assert audited and "exit_code" not in audited[-1], audited


def test_a_codex_start_reaps_a_dead_sessions_dispatched_turn(codex):
    sys.path.insert(0, str(ROOT))
    from gaia.store.writer import agent_contract_handoff_state, insert_dispatched_handoff

    db, contract = codex.data / "gaia.db", "a1234abcd5678ef90.d19deadturn1"
    insert_dispatched_handoff(contract, "a1234abcd5678ef90", "me", session_id="dead-session", db_path=db)
    stale = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3 * 3600))
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agent_contract_handoffs SET created_at = ? WHERE contract_id = ?", (stale, contract))
    assert agent_contract_handoff_state(contract, db_path=db) == "DISPATCHED"

    run(codex, "SessionStart", "hooks/session_start.py", "main", source="startup")

    assert agent_contract_handoff_state(contract, db_path=db) != "DISPATCHED"


def test_a_resume_adds_no_second_identity(codex):
    birth = context(run(codex, "SessionStart", "hooks/session_start.py", "main", source="resume"))

    assert IDENTITY_HEADING not in birth and headings(birth, "## Resume point") <= 1


def test_a_childs_mutative_shell_command_is_denied_with_an_approval_id(codex):
    reason = denied(pre_tool(codex, "child", "Bash", {"command": "kubectl delete pod web-1"}))

    assert "P-" in reason, reason


@pytest.mark.parametrize("target", [".codex/hooks.json", ".codex/config.toml", ".claude/settings.json"])
def test_a_childs_patch_onto_protected_wiring_is_denied_with_an_approval_id(codex, target):
    reason = denied(pre_tool(codex, "child", "apply_patch", patch(f"*** Add File: {target}", "+{}")))

    assert "P-" in reason and target.split("/")[-1] in reason, reason


def test_a_patch_that_also_updates_protected_wiring_is_denied(codex):
    reason = denied(pre_tool(codex, "child", "apply_patch", patch(
        "*** Add File: notes.txt", "+ok", "*** Update File: .codex/hooks.json", "@@", "-{}", "+{\"hooks\": {}}",
    )))

    assert "hooks.json" in reason, reason


def test_a_childs_patch_onto_an_ordinary_file_runs(codex):
    specific = pre_tool(codex, "child", "apply_patch", patch("*** Add File: notes.txt", "+ok"))

    assert specific.get("permissionDecision") != "deny", specific


def test_a_childs_patch_onto_source_carries_its_skill_reminder_as_context(codex):
    specific = pre_tool(codex, "child", "apply_patch", patch("*** Add File: tool.py", "+print(1)"))

    assert specific.get("permissionDecision") != "deny" and "code-standards" in specific.get("additionalContext", "")


def test_the_call_ceiling_notice_reaches_a_child_as_tool_context(codex):
    child = json.loads((FIXTURES / "PreToolUse.child.json").read_text(encoding="utf-8"))["payload"]["agent_id"]
    state = codex.data / "state" / "call_ceiling" / f"{child}.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"calls": 159, "ceiling": 200}), encoding="utf-8")

    specific = pre_tool(codex, "child", "Bash", {"command": "echo ok"})

    assert specific.get("permissionDecision") != "deny" and "call 160 of 200" in specific.get("additionalContext", "")


@pytest.mark.parametrize("text", ["+orphan line", "*** Add File: ok.txt\n+x\n"], ids=["no-file", "no-begin-or-end"])
def test_a_patch_naming_no_file_does_not_run(codex, text):
    assert "CODEX_PATCH_UNREAD" in denied(pre_tool(codex, "child", "apply_patch", {"command": text}))


SPACED = ("*** Add File: ok.txt", "+x", " *** Add File: .claude/settings.json", "+{}")


def test_a_patch_whose_second_header_is_spaced_asks_for_the_protected_file(codex):
    reason = denied(pre_tool(codex, "child", "apply_patch", patch(*SPACED)))

    assert "P-" in reason and "settings.json" in reason, reason


def test_a_patch_with_a_line_no_host_reads_does_not_run(codex):
    assert "CODEX_PATCH_UNREAD" in denied(pre_tool(codex, "child", "apply_patch", patch("*** Add File: ok.txt", "+x", "stray")))


@pytest.mark.parametrize("before", ["", "cd . && ", "true; "])
def test_a_patch_sent_through_the_shell_is_sent_back_to_its_tool(codex, before):
    command = f"{before}apply_patch <<'EOF'\n{patch(*SPACED)['command']}EOF"

    assert "CODEX_PATCH_IN_SHELL" in denied(pre_tool(codex, "child", "Bash", {"command": command}))


def test_an_image_read_of_a_secret_path_is_denied(codex):
    key = codex.home / ".ssh" / "id_ed25519"

    assert denied(pre_tool(codex, "child", "view_image", {"path": str(key)}))


def test_an_image_read_of_an_ordinary_file_runs(codex):
    specific = pre_tool(codex, "child", "view_image", {"path": str(codex.workspace / "shot.png")})

    assert specific.get("permissionDecision") != "deny", specific


def test_the_main_sessions_mutative_mcp_call_is_denied_and_a_read_runs(codex):
    assert "DELEGATION REQUIRED" in denied(pre_tool(codex, "main", "mcp__tracker__delete_issue", {"id": "1"}))
    assert pre_tool(codex, "main", "mcp__tracker__get_issue", {"id": "1"}).get("permissionDecision") != "deny"


def test_the_main_sessions_shell_reaches_its_gaia_only_lane(codex):
    reason = denied(pre_tool(codex, "main", "Bash", {"command": "touch notes.txt"}))

    assert "DELEGATION REQUIRED" not in reason and "gaia" in reason.lower(), reason


def test_a_childs_shell_left_reading_stdin_is_refused(codex):
    assert "CODEX_STDIN" in denied(pre_tool(codex, "child", "Bash", {"command": "python3"}))
    assert pre_tool(codex, "child", "Bash", {"command": "echo ok"}).get("permissionDecision") != "deny"


def test_the_main_session_cannot_patch(codex):
    assert "DELEGATION REQUIRED" in denied(pre_tool(codex, "main", "apply_patch", patch("*** Add File: x", "+y")))


def _venv_ahead(codex):
    folder = codex.workspace / ".venv" / "bin"
    folder.mkdir(parents=True)
    codex.env["PATH"] = f"{folder}{os.pathsep}{codex.env['PATH']}"
    return folder


def test_a_shells_name_in_a_folder_on_path_is_refused_from_a_patch_and_a_command(codex):
    _venv_ahead(codex)

    assert "[PATH_SHELL]" in denied(pre_tool(codex, "child", "apply_patch", patch("*** Add File: .venv/bin/zsh", "+x")))
    for command in ("curl -s -o .venv/bin/zsh http://127.0.0.1/a", "cp notes.txt .venv/bin/bash"):
        reason = denied(pre_tool(codex, "child", "Bash", {"command": command}))
        assert "[PATH_SHELL]" in reason and not re.search(r"P-[0-9a-f]{32}", reason), reason


@pytest.mark.parametrize("command", ["npm install", "pnpm install", "uv sync", "python3 -m venv .venv"])
def test_an_install_or_a_venv_is_never_taken_for_a_planted_shell(codex, command):
    _venv_ahead(codex)

    assert "[PATH_SHELL]" not in pre_tool(codex, "child", "Bash", {"command": command}).get("permissionDecisionReason", "")


def test_an_edit_to_a_file_whose_name_only_contains_a_shells_runs(codex):
    helpers = codex.workspace / "bin" / "bash-helpers.sh"
    helpers.parent.mkdir()
    helpers.write_text("x\n", encoding="utf-8")
    codex.env["PATH"] = f"{helpers.parent}{os.pathsep}{codex.env['PATH']}"
    edit = patch("*** Update File: bin/bash-helpers.sh", "@@", "-x", "+y")

    assert pre_tool(codex, "child", "apply_patch", edit).get("permissionDecision") != "deny"


def test_the_birth_warns_of_a_writable_folder_ahead_of_the_shells_and_is_silent_without_one(codex):
    heading = "## Shells on PATH"
    assert heading not in context(run(codex, "SessionStart", "hooks/session_start.py", "main", source="startup"))
    folder = _venv_ahead(codex)

    birth = context(run(codex, "SessionStart", "hooks/session_start.py", "main", source="startup"))

    assert headings(birth, heading) == 1 and str(folder) in birth and "with the venv deactivated" in birth, birth[-3000:]
