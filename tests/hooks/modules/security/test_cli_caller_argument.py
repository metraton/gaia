"""A gaia CLI write names its caller, and the hook holds that name to the host's payload."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
for _p in (str(_REPO_ROOT / "hooks"), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from gaia.agent_identity import MAIN_SESSION_CALLER  # noqa: E402
from modules.security import cli_caller_guard as caller_guard  # noqa: E402
from modules.security import gaia_cli_only_guard as orchestrator_lane  # noqa: E402
from modules.tools.bash_validator import BashValidator  # noqa: E402

TURN = "a1b2c3d4e5f60718"
OTHER_TURN = "affffeeeeddddcccc"
SUBAGENT = {"agent_id": TURN, "agent_type": "gaia-system", "session_id": "parent"}


@pytest.fixture(autouse=True)
def _own_store(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia_data"))
    monkeypatch.delenv("GAIA_DB", raising=False)


def _validate(command: str, payload: dict):
    return BashValidator().validate(
        command, is_subagent=bool(payload.get("agent_id")),
        agent_type=payload.get("agent_type", ""), hook_payload=payload,
    )


@pytest.mark.parametrize("command", [
    f"gaia evidence add --brief b --ac AC-1 --caller {TURN} --kind log --path x",
    f"gaia worktree create --caller={TURN} --project gaia --contract-id c.1 --agent-id c",
    f"gaia approvals request-set --command 'rm -r /x' --caller {TURN}",
])
def test_a_subagent_write_naming_its_own_turn_runs(command):
    assert caller_guard.check(command, TURN) == (True, None)


def test_a_subagent_write_naming_no_caller_is_denied_with_the_form_to_run():
    allowed, reason = caller_guard.check("gaia evidence add --brief b --ac AC-1", TURN)
    assert not allowed
    assert f"gaia evidence add --caller {TURN}" in reason

    result = _validate("gaia evidence add --brief b --ac AC-1", SUBAGENT)
    assert not result.allowed
    assert result.rule == "floor.cli-caller"
    assert not getattr(result, "approval_id", None)


def test_a_subagent_naming_another_turn_or_the_main_session_is_denied():
    for named in (OTHER_TURN, MAIN_SESSION_CALLER):
        allowed, reason = caller_guard.check(f"gaia evidence add --caller {named}", TURN)
        assert not allowed
        assert named in reason and TURN in reason


def test_the_main_session_names_itself_and_nothing_else():
    assert caller_guard.check(f"gaia brief new --caller {MAIN_SESSION_CALLER}", "") == (True, None)
    allowed, reason = caller_guard.check("gaia brief new --title x", "")
    assert not allowed and f"--caller {MAIN_SESSION_CALLER}" in reason
    allowed, reason = caller_guard.check(f"gaia brief new --caller {TURN}", "")
    assert not allowed and TURN in reason


@pytest.mark.parametrize("command", [
    "gaia memory search 'caller argument'",
    "gaia contract view --draft-id x.y",
    "gaia task show --id 1321",
    "gaia doctor",
    "gaia memory add --help",
    "gaia --version",
    "gaia",
    "git commit -m 'gaia memory add'",
])
def test_a_read_needs_no_caller(command):
    assert caller_guard.check(command, TURN) == (True, None)
    assert caller_guard.check(command, "") == (True, None)


def test_a_read_flag_that_writes_makes_the_read_a_write():
    allowed, _ = caller_guard.check("gaia doctor --fix", TURN)
    assert not allowed


def test_a_contract_write_names_its_turn_through_its_draft_id():
    assert caller_guard.check("gaia contract set --draft-id x.y a.b 1", TURN) == (True, None)
    assert not caller_guard.check("gaia contract init", TURN)[0]


def test_every_gaia_call_of_a_chain_is_judged():
    allowed, _ = caller_guard.check(
        f"gaia memory search x && gaia evidence add --caller {TURN} ; gaia paths", TURN,
    )
    assert not allowed


def test_a_gaia_write_in_a_script_a_subagent_runs_meets_the_caller_rule(tmp_path):
    (tmp_path / "helper.sh").write_text("gaia evidence add --brief b --ac AC-1\n")
    script = tmp_path / "write.sh"
    script.write_text("#!/bin/bash\nbash helper.sh\n")

    result = _validate(f"bash {script}", dict(SUBAGENT, cwd=str(tmp_path)))
    assert not result.allowed and result.rule == "floor.cli-caller"
    (tmp_path / "helper.sh").write_text(f"gaia evidence add --brief b --ac AC-1 --caller {TURN}\n")
    assert caller_guard.check_scripts(f"bash {script}", TURN, str(tmp_path)) == (True, None)
    assert caller_guard.check_scripts(f"bash {script}", "", str(tmp_path)) == (True, None)


def test_a_script_running_a_file_gaia_cannot_read_asks_a_subagent(tmp_path):
    (tmp_path / "tool").write_bytes(b"\x7fELF\x00\x00gaia evidence add --caller main")
    script = tmp_path / "run.sh"
    script.write_text("#!/bin/bash\n./tool\n")

    result = _validate(f"bash {script}", dict(SUBAGENT, cwd=str(tmp_path)))
    assert not result.allowed and result.withheld[0] == "unknown.dynamic-span"
    assert caller_guard.runs_unread_script(f"bash {script}", str(tmp_path)) == f"bash {script}"
    (tmp_path / "tool").write_text("echo built\n")
    assert _validate(f"bash {script}", dict(SUBAGENT, cwd=str(tmp_path))).allowed


def test_a_heredoc_body_naming_gaia_is_data_not_a_call():
    command = (
        f"gaia contract fill --draft-id x.y --json-file - <<'EOF'\n"
        f'{{"open_gaps": ["gaia evidence add was not run"]}}\nEOF'
    )
    assert _validate(command, SUBAGENT).rule != "floor.cli-caller"


@pytest.mark.parametrize("command", [
    "gaia context query 'SELECT count(*) FROM briefs'",
    "gaia ac list some-brief",
    "gaia contract chain --contract-id x.y --json",
    "gaia cleanup --prune --dry-run",
    "gaia task --workspace me list",
])
def test_a_subagent_read_outside_the_orchestrator_lane_needs_no_caller(command):
    assert caller_guard.check(command, TURN) == (True, None)


def test_every_verb_the_cli_defines_is_classified():
    from modules.events.gaia_cli_grammar import SUBCOMMANDS

    leaves = {f"{group} {verb}".strip() for group, verbs in SUBCOMMANDS.items() for verb in verbs.split()
              if f"{group} {verb}".strip() not in SUBCOMMANDS}
    assert leaves - caller_guard.READ_VERBS - caller_guard.WRITE_VERBS == set()


def _other_install(tmp_path):
    root = tmp_path / "node_modules" / "@jaguilar87" / "gaia"
    (root / "bin").mkdir(parents=True)
    (root / "package.json").write_text('{"name": "@jaguilar87/gaia", "version": "5.7.0"}')
    (root / "bin" / "gaia").write_text("#!/usr/bin/env python3\n")
    return root


def test_another_install_may_wire_itself_but_never_writes_unnamed(tmp_path):
    gaia = _other_install(tmp_path) / "bin" / "gaia"
    assert caller_guard.check(f"{gaia} update --workspace {tmp_path}", TURN, str(tmp_path)) == (True, None)
    assert not caller_guard.check(f"{gaia} memory add --name x", TURN, str(tmp_path))[0]


def test_the_orchestrator_lane_admits_the_caller_on_any_of_its_verbs(monkeypatch):
    gaia = "/abs/path/bin/gaia"
    monkeypatch.setattr(orchestrator_lane, "is_trusted_gaia_binary", lambda token: token == gaia)
    for command in (
        f"{gaia} memory add --caller main --name x --type project --body y",
        f"{gaia} approvals reject 12 --caller main",
        f"{gaia} task set-status b 1 done --caller=main",
    ):
        assert orchestrator_lane.check(command, {}) == (True, None), command
