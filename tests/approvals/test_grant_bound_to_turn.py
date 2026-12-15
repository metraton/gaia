"""A signed command runs at most once, and only for the turn that requested it."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
for _path in (_REPO_ROOT, _REPO_ROOT / "hooks", _REPO_ROOT / "bin"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from gaia import agent_identity  # noqa: E402
from gaia.approvals import core, store  # noqa: E402
from tests.conftest import copy_bootstrapped_db  # noqa: E402

SESSION = "ses-turn-binding"
AGENT_TYPE = "gaia-system"
TURN_A = "a1111111111111111"
TURN_B = "b2222222222222222"
PUSH = "git push origin main"
_IDENTITY_VARS = (
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "GAIA_HOST_SESSION_ID",
    "GAIA_DISPATCH_AGENT", "GAIA_DISPATCH_TURN",
)
_PHRASES = {"does": "Pushes main.", "impact": "The remote main advances."}


@pytest.fixture
def repo(tmp_path, monkeypatch, bootstrapped_db_template):
    db = copy_bootstrapped_db(bootstrapped_db_template, tmp_path / "data" / "gaia.db")
    monkeypatch.setenv("GAIA_DB", str(db))
    monkeypatch.setenv("GAIA_DATA_DIR", str(db.parent))
    for name in _IDENTITY_VARS:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    from modules.core.paths import clear_path_cache

    clear_path_cache()
    folder = tmp_path / "repo"
    folder.mkdir()
    return str(folder)


def _run(repo: str, command: str, *, turn: str | None, call: str, session: str = SESSION,
         agent_type: str = AGENT_TYPE):
    from modules.tools.bash_validator import BashValidator

    payload = {"session_id": session, "cwd": repo, "tool_use_id": call, "agent_type": agent_type,
               "tool_name": "Bash", "tool_input": {"command": command}}
    if turn:
        payload["agent_id"] = turn
    return BashValidator().validate(
        command, is_subagent=bool(turn), session_id=session, agent_type=agent_type, hook_payload=payload,
    )


def _approve(approval_id: str) -> None:
    from cli.approvals import cmd_approve

    assert cmd_approve(argparse.Namespace(approval_id=approval_id, yes=True, json=True)) == 0


def _signed_by_a(repo: str) -> str:
    blocked = _run(repo, PUSH, turn=TURN_A, call="call-block")
    assert not blocked.allowed and blocked.approval_id
    _approve(blocked.approval_id)
    return blocked.approval_id


def _set_signed(repo: str, *, turn: str, agent_type: str = AGENT_TYPE) -> str:
    approval_id = core.request_command_set(
        [{"command": PUSH, "cwd": repo, "expect_exit": [], **_PHRASES}],
        what="Push main", question="Push main?", session_id=SESSION, agent_id=agent_type,
        rollback="Revert the push.", verification="git log origin/main", shared_state="Yes: main.",
        turn=turn,
    )
    _approve(approval_id)
    return approval_id


def test_a_reactive_block_seals_the_payload_turn_and_only_that_turn_spends_it(repo):
    approval_id = _signed_by_a(repo)
    assert json.loads(store.get_by_id(approval_id)["payload_json"])["requested_turn"] == TURN_A

    fresh = _run(repo, PUSH, turn=TURN_B, call="call-b")
    elsewhere = _run(repo, PUSH, turn=TURN_A, call="call-other-session", session="ses-other")
    resumed = _run(repo, PUSH, turn=TURN_A, call="call-a")
    again = _run(repo, PUSH, turn=TURN_A, call="call-a-again")

    assert not fresh.allowed and fresh.approval_id not in (None, approval_id)
    assert not elsewhere.allowed and elsewhere.approval_id not in (None, approval_id)
    assert resumed.allowed and resumed.consumed_approval_id == approval_id
    assert not again.allowed and again.approval_id not in (None, approval_id)


def test_two_parallel_identical_calls_on_one_grant_let_exactly_one_through(repo, monkeypatch):
    from modules.tools import bash_validator

    approval_id = _signed_by_a(repo)
    real = bash_validator.check_approval_grant
    seen: list = []

    def read_before_either_consumes(*args, **kwargs):
        if not seen:
            seen.append(real(*args, **kwargs))
        return seen[0]

    monkeypatch.setattr(bash_validator, "check_approval_grant", read_before_either_consumes)
    first = _run(repo, PUSH, turn=TURN_A, call="call-1")
    second = _run(repo, PUSH, turn=TURN_A, call="call-2")

    assert first.allowed and first.consumed_approval_id == approval_id
    assert not second.allowed


def test_a_set_item_is_spent_only_by_the_turn_that_requested_it(repo):
    approval_id = _set_signed(repo, turn=TURN_A)

    fresh = _run(repo, PUSH, turn=TURN_B, call="call-b")
    own = _run(repo, PUSH, turn=TURN_A, call="call-a")

    assert not fresh.allowed and fresh.consumed_approval_id is None
    assert own.allowed and own.consumed_approval_id == approval_id


def test_a_main_session_set_is_spent_by_the_main_session_and_never_by_a_subagent(repo):
    named = "developer"
    approval_id = _set_signed(repo, turn=agent_identity.MAIN_SESSION_CALLER, agent_type=named)

    subagent = _run(repo, PUSH, turn=TURN_B, call="call-sub", agent_type=named)
    main = _run(repo, PUSH, turn=None, call="call-main", agent_type=named)

    assert not subagent.allowed and subagent.consumed_approval_id is None
    assert main.allowed and main.consumed_approval_id == approval_id


def test_a_main_session_reactive_block_seals_the_main_session_value(repo):
    blocked = _run(repo, PUSH, turn=None, call="call-main", agent_type="developer")

    payload = json.loads(store.get_by_id(blocked.approval_id)["payload_json"])
    assert payload["requested_turn"] == agent_identity.MAIN_SESSION_CALLER


def test_a_turn_literally_named_main_is_not_the_main_session(repo):
    blocked = _run(repo, PUSH, turn=None, call="call-main", agent_type="developer")
    _approve(blocked.approval_id)

    spoof = _run(repo, PUSH, turn=agent_identity.MAIN_SESSION_CALLER, call="call-spoof", agent_type="developer")
    main = _run(repo, PUSH, turn=None, call="call-main-again", agent_type="developer")

    assert not spoof.allowed and spoof.consumed_approval_id is None and spoof.approval_id is None
    assert main.allowed and main.consumed_approval_id == blocked.approval_id


def _request_set(repo: str, *caller: str, **identity: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in _IDENTITY_VARS}
    env.update(CLAUDE_CODE_SESSION_ID=SESSION, **identity)
    agent = [] if "GAIA_DISPATCH_AGENT" in identity or caller else ["--agent-id", AGENT_TYPE]
    return subprocess.run(
        [sys.executable, str(_REPO_ROOT / "bin" / "gaia"), "approvals", "request-set", *caller,
         "--command", PUSH, "--cwd", repo, "--what", "Push main", "--question", "Push main?",
         "--does", _PHRASES["does"], "--impact", _PHRASES["impact"], "--rollback", "Revert it.",
         "--verification", "git log", "--shared-state", "Yes: main.", *agent, "--json"],
        capture_output=True, text=True, env=env, timeout=60,
    )


@pytest.mark.parametrize("identity", [
    {},
    {"GAIA_DISPATCH_AGENT": AGENT_TYPE, "GAIA_DISPATCH_TURN": TURN_A},
], ids=["no-injected-identity", "injected-identity"])
def test_request_set_seals_the_turn_its_caller_argument_names(repo, identity):
    from gaia.store import writer

    writer.insert_dispatched_handoff(f"{TURN_A}.born0000", TURN_A, "turnws", agent_name=AGENT_TYPE,
                                     session_id=SESSION)
    writer.stamp_harness_agent_id(f"{TURN_A}.born0000", TURN_A)
    done = _request_set(repo, "--caller", TURN_A, **identity)

    assert done.returncode == 0, done.stderr
    approval_id = json.loads(done.stdout)["approval_id"]
    assert json.loads(store.get_by_id(approval_id)["payload_json"])["requested_turn"] == TURN_A


def test_a_dispatched_request_naming_no_caller_is_refused_rather_than_sealed_for_no_turn(repo):
    done = _request_set(repo, GAIA_DISPATCH_AGENT=AGENT_TYPE, GAIA_DISPATCH_TURN=TURN_A)

    assert done.returncode != 0
    assert "--caller" in done.stdout + done.stderr
    assert store.get_pending(all_sessions=True) == []


@pytest.mark.parametrize("turn, caller", [(TURN_A, TURN_A), (None, agent_identity.MAIN_SESSION_CALLER)],
                         ids=["subagent", "main-session"])
def test_the_request_line_a_denial_prints_names_the_caller_that_can_spend_it(repo, turn, caller):
    blocked = _run(repo, PUSH, turn=turn, call="call-block", agent_type="developer")

    denial = blocked.block_response["hookSpecificOutput"]["permissionDecisionReason"]
    line = next(text for text in denial.splitlines() if "gaia approvals request-set" in text)
    assert line.endswith(f"--caller {caller}")


@pytest.mark.parametrize("injected", [False, True], ids=["no-injected-identity", "injected-identity"])
def test_a_turn_withdraws_only_its_own_request(repo, monkeypatch, injected):
    theirs = _run(repo, PUSH, turn=TURN_B, call="call-b").approval_id
    mine = _run(repo, "git push --force origin feature-x", turn=TURN_A, call="call-a").approval_id
    if injected:
        monkeypatch.setenv("GAIA_DISPATCH_AGENT", AGENT_TYPE)
        monkeypatch.setenv("GAIA_DISPATCH_TURN", TURN_A)
    agent_identity.bind_caller(TURN_A)

    with pytest.raises(core.ForeignRequestError):
        core.require_own_turn(theirs)
    core.require_own_turn(mine)


def test_the_main_session_caller_keeps_the_full_withdraw_scope(repo):
    theirs = _run(repo, PUSH, turn=TURN_B, call="call-b").approval_id
    agent_identity.bind_caller(agent_identity.MAIN_SESSION_CALLER)

    core.require_own_turn(theirs)
