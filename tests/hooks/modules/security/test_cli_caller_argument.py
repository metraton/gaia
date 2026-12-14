"""A gaia CLI write names its caller, and the hook holds that name to the host's.

The agent writes ``--caller <turn>`` (a subagent: the payload ``agent_id``;
the main session: ``main``). The hook compares it with the payload and denies a
write that names nobody or somebody else, naming the exact form to run; it
never edits the command. Reads need no caller, and a contract write's
``--draft-id`` already names its turn.
"""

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


def test_a_heredoc_body_naming_gaia_is_data_not_a_call():
    command = (
        f"gaia contract fill --draft-id x.y --json-file - <<'EOF'\n"
        f'{{"open_gaps": ["gaia evidence add was not run"]}}\nEOF'
    )
    assert _validate(command, SUBAGENT).rule != "floor.cli-caller"


def test_the_orchestrator_lane_admits_the_caller_on_any_of_its_verbs(monkeypatch):
    gaia = "/abs/path/bin/gaia"
    monkeypatch.setattr(orchestrator_lane, "is_trusted_gaia_binary", lambda token: token == gaia)
    for command in (
        f"{gaia} memory add --caller main --name x --type project --body y",
        f"{gaia} approvals reject 12 --caller main",
        f"{gaia} task set-status b 1 done --caller=main",
    ):
        assert orchestrator_lane.check(command, {}) == (True, None), command
