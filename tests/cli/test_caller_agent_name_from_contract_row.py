"""A gaia call naming a verified turn is judged as the agent its hook-born contract row records, never as a human."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import copy_bootstrapped_db

_REPO_ROOT = Path(__file__).resolve().parents[2]
for _path in (_REPO_ROOT, _REPO_ROOT / "hooks"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

GAIA = _REPO_ROOT / "bin" / "gaia"
SESSION = "ses-caller-name"
WORKSPACE = "callerws"
BRIEF = "caller-brief"
TURN = "a1111111111111111"
_IDENTITY_VARS = (
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "GAIA_HOST_SESSION_ID",
    "GAIA_DISPATCH_AGENT", "GAIA_DISPATCH_TURN",
)


@pytest.fixture()
def data(tmp_path, monkeypatch, bootstrapped_db_template):
    db = copy_bootstrapped_db(bootstrapped_db_template, tmp_path / "db" / "gaia.db")
    monkeypatch.setenv("GAIA_DB", str(db))
    monkeypatch.setenv("GAIA_DATA_DIR", str(db.parent))
    for name in _IDENTITY_VARS:
        monkeypatch.delenv(name, raising=False)
    from modules.core.paths import clear_path_cache

    clear_path_cache()
    paths = {"data": db.parent, "db": db}
    for args in (
        ("brief", "new", BRIEF, "--headless", "--title", "Caller brief", "--workspace", WORKSPACE),
        ("brief", "ac", "add", BRIEF, "--id", "AC-1", "--description", "Holds.", "--workspace", WORKSPACE),
    ):
        done = _gaia(paths, *args)
        assert done.returncode == 0, done.stderr
    return paths


def _gaia(data: dict, *args: str, **identity: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in _IDENTITY_VARS}
    env.update(GAIA_DATA_DIR=str(data["data"]), GAIA_DB=str(data["db"]), **identity)
    return subprocess.run(
        [sys.executable, str(GAIA), *args], capture_output=True, text=True, env=env, timeout=60,
    )


def _born(turn: str, agent_name: str) -> str:
    """Birth the contract row the hook writes for *turn* of *agent_name*; return its contract id."""
    from gaia.store import writer

    agent_id = "a" + secrets.token_hex(8)
    contract_id = f"{agent_id}.{secrets.token_hex(6)}"
    writer.insert_dispatched_handoff(contract_id, agent_id, WORKSPACE, agent_name=agent_name, session_id=SESSION)
    writer.stamp_harness_agent_id(contract_id, turn)
    return contract_id


def _finalize(contract_id: str, envelope: dict) -> None:
    from gaia.store import writer

    agent_id = contract_id.split(".")[0]
    writer.finalize_agent_contract_handoff(
        contract_id, agent_id, WORKSPACE, "APPROVAL_REQUEST", json.dumps(envelope), session_id=SESSION,
    )


def _resume(turn: str) -> None:
    from modules.agents.dispatch_lifecycle import _resumed_links

    assert _resumed_links(turn) is not None


_STATE_WRITE = ("brief", "set-status", BRIEF, "open", "--workspace", WORKSPACE)
_EVIDENCE_ADD = ("evidence", "add", "--brief", BRIEF, "--ac", "AC-1", "--type", "text", "--text", "ok",
                 "--workspace", WORKSPACE)
_APPROVALS_VERB = ("approvals", "request-set", "--command", "git push origin main", "--cwd", "/tmp",
                   "--what", "Push main", "--question", "Push?", "--does", "Pushes main.",
                   "--impact", "Main advances.", "--rollback", "Revert it.", "--verification", "git log",
                   "--shared-state", "Yes: main.", "--agent-id", "gaia-orchestrator", "--json")
_FAMILIES = {
    "state-write": ("developer", _STATE_WRITE),
    "evidence-add": ("general-purpose", _EVIDENCE_ADD),
    "approvals-verb": ("developer", _APPROVALS_VERB),
}


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_a_verified_subagent_caller_is_judged_as_its_agent(data, family):
    agent, args = _FAMILIES[family]
    _born(TURN, agent)

    done = _gaia(data, *args, "--caller", TURN, CLAUDE_CODE_SESSION_ID=SESSION)

    assert done.returncode != 0, done.stdout
    assert agent in done.stdout + done.stderr


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_the_same_write_from_a_terminal_is_a_human_s(data, family):
    _, args = _FAMILIES[family]
    if family == "approvals-verb":
        args = (*args, "--session-id", SESSION)

    done = _gaia(data, *args)

    assert done.returncode == 0, done.stderr


def test_a_resumed_turn_is_judged_as_its_agent_and_the_stored_name_wins(data):
    contract_id = _born(TURN, "developer")
    _finalize(contract_id, {"agent_status": {"agent_state": "APPROVAL_REQUEST"},
                            "agent_name": "gaia-orchestrator"})
    _resume(TURN)

    done = _gaia(data, *_STATE_WRITE, "--caller", TURN, CLAUDE_CODE_SESSION_ID=SESSION)

    assert done.returncode != 0
    assert "developer" in done.stdout + done.stderr


@pytest.mark.parametrize("chain", ["no-row", "finalized-without-a-name"])
def test_a_turn_whose_chain_records_no_agent_is_refused(data, chain):
    if chain == "finalized-without-a-name":
        from gaia.store import writer

        _finalize(f"{TURN}.{secrets.token_hex(6)}", {"agent_status": {"agent_state": "COMPLETE"}})
        rows = writer.list_agent_contract_handoffs(agent_id=TURN)
        writer.stamp_harness_agent_id(rows[0]["contract_id"], TURN)

    done = _gaia(data, *_STATE_WRITE, "--caller", TURN, CLAUDE_CODE_SESSION_ID=SESSION)

    assert done.returncode == 2
    assert "fresh dispatch" in done.stderr


def test_the_main_session_value_keeps_its_verdict_and_needs_no_row(data):
    done = _gaia(data, *_STATE_WRITE, "--caller", "main", CLAUDE_CODE_SESSION_ID=SESSION)

    assert done.returncode == 0, done.stderr


def test_an_exported_agent_that_agrees_changes_nothing_and_one_that_disagrees_is_refused(data):
    _born(TURN, "developer")
    identity = {"GAIA_HOST_SESSION_ID": SESSION, "GAIA_DISPATCH_TURN": TURN}

    agrees = _gaia(data, *_STATE_WRITE, "--caller", TURN, GAIA_DISPATCH_AGENT="developer", **identity)
    disagrees = _gaia(data, *_STATE_WRITE, "--caller", TURN, GAIA_DISPATCH_AGENT="gaia-orchestrator", **identity)

    assert agrees.returncode != 0 and "developer" in agrees.stdout + agrees.stderr
    assert disagrees.returncode == 2 and "developer" in disagrees.stderr
