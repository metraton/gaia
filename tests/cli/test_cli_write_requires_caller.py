"""Under a host session a gaia write naming no caller does not run; `gaia paths` is the write, seen on disk."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import copy_bootstrapped_db
from tests.fixtures.agent_ids import valid_agent_id

_REPO_ROOT = Path(__file__).resolve().parents[2]
GAIA = _REPO_ROOT / "bin" / "gaia"
_IDENTITY_VARS = (
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "GAIA_HOST_SESSION_ID",
    "GAIA_DISPATCH_AGENT", "GAIA_DISPATCH_TURN",
)


@pytest.fixture()
def data(tmp_path, bootstrapped_db_template):
    db = copy_bootstrapped_db(bootstrapped_db_template, tmp_path / "db" / "gaia.db")
    return {"data": tmp_path / "data", "db": db}


def _run(data: dict, *args: str, **identity: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in _IDENTITY_VARS}
    env.update(GAIA_DATA_DIR=str(data["data"]), GAIA_DB=str(data["db"]), **identity)
    return subprocess.run(
        [sys.executable, str(GAIA), *args], capture_output=True, text=True, env=env, timeout=60,
    )


def _wrote(data: dict) -> bool:
    return (data["data"] / "scratch").is_dir()


def test_a_write_naming_no_caller_under_a_host_session_is_refused_with_the_form(data):
    done = _run(data, "paths", CLAUDE_CODE_SESSION_ID="host-session")
    assert done.returncode == 2
    assert "gaia paths --caller main" in done.stderr
    assert "gaia paths --caller <" in done.stderr
    assert not _wrote(data)


def test_the_main_session_naming_itself_writes(data):
    done = _run(data, "paths", "--caller", "main", CLAUDE_CODE_SESSION_ID="host-session")
    assert done.returncode == 0, done.stderr
    assert _wrote(data)


def test_a_terminal_with_no_host_session_needs_no_caller(data):
    done = _run(data, "paths")
    assert done.returncode == 0, done.stderr
    assert _wrote(data)


def test_a_read_needs_no_caller(data):
    assert _run(data, "now", CLAUDE_CODE_SESSION_ID="host-session").returncode == 0


@pytest.mark.parametrize("args", [
    ("context", "query", "SELECT count(*) FROM briefs"),
    ("contract", "chain", "--contract-id", "a0000000000000000.none"),
    ("scan", "--dry-run"),
])
def test_a_read_outside_the_orchestrator_lane_needs_no_caller(data, args):
    done = _run(data, *args, CLAUDE_CODE_SESSION_ID="host-session")
    assert "names no caller" not in done.stderr


def test_an_exported_dispatch_agent_names_no_caller_under_claude_code(data):
    """Claude Code exports no Gaia identity to a subagent shell, so a variable found there stands for no one."""
    done = _run(data, "paths", CLAUDE_CODE_SESSION_ID="host-session",
                GAIA_DISPATCH_AGENT="gaia-system", GAIA_DISPATCH_TURN="turn-me")
    assert done.returncode == 2 and "names no caller" in done.stderr, done.stderr
    assert not _wrote(data)


def test_the_dispatch_agent_opencode_exports_still_names_a_subagent(data):
    done = _run(data, "paths", GAIA_HOST_SESSION_ID="ses_child",
                GAIA_DISPATCH_AGENT="gaia-system", GAIA_DISPATCH_TURN="turn-me")
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("named", ["turn-other", "main"])
def test_a_caller_that_disagrees_with_the_exported_turn_is_refused(data, named):
    done = _run(data, "paths", "--caller", named, GAIA_HOST_SESSION_ID="ses_child",
                GAIA_DISPATCH_AGENT="gaia-system", GAIA_DISPATCH_TURN="turn-me")
    assert done.returncode == 2
    assert named in done.stderr and "turn-me" in done.stderr
    assert not _wrote(data)


def test_a_caller_that_agrees_with_the_exported_turn_writes(data):
    done = _run(data, "paths", "--caller=turn-me", GAIA_HOST_SESSION_ID="ses_child",
                GAIA_DISPATCH_AGENT="gaia-system", GAIA_DISPATCH_TURN="turn-me")
    assert done.returncode == 0, done.stderr
    assert _wrote(data)


BORN_TURN = valid_agent_id("cli-caller-born-turn")


def _born_as(data: dict, agent_name: str, monkeypatch) -> None:
    """Write the hook-born row of BORN_TURN, dispatched as *agent_name*."""
    from gaia.store.writer import insert_dispatched_handoff, stamp_harness_agent_id

    monkeypatch.delenv("GAIA_DISPATCH_AGENT", raising=False)
    contract_id = f"{BORN_TURN}.born"
    insert_dispatched_handoff(
        contract_id=contract_id, agent_id=BORN_TURN, workspace="me", session_id="ses_child",
        kind="task_execution", agent_name=agent_name, db_path=data["db"],
    )
    stamp_harness_agent_id(contract_id, BORN_TURN, db_path=data["db"])


def test_an_exported_agent_that_disagrees_with_the_callers_born_row_is_refused(data, monkeypatch):
    _born_as(data, "gaia-system", monkeypatch)
    done = _run(data, "paths", "--caller", BORN_TURN, GAIA_HOST_SESSION_ID="ses_child",
                GAIA_DISPATCH_AGENT="developer", GAIA_DISPATCH_TURN=BORN_TURN)
    assert done.returncode == 2, done.stderr
    assert "dispatched as gaia-system" in done.stderr
    assert "GAIA_DISPATCH_AGENT=developer" in done.stderr
    assert not _wrote(data)


@pytest.mark.parametrize("exported", ["gaia-system", "gaia:gaia-system"])
def test_an_exported_agent_that_agrees_with_the_callers_born_row_writes(data, monkeypatch, exported):
    _born_as(data, "gaia-system", monkeypatch)
    done = _run(data, "paths", "--caller", BORN_TURN, GAIA_HOST_SESSION_ID="ses_child",
                GAIA_DISPATCH_AGENT=exported, GAIA_DISPATCH_TURN=BORN_TURN)
    assert done.returncode == 0, done.stderr
    assert _wrote(data)


def test_the_named_caller_is_the_turn_every_reader_sees(monkeypatch):
    from gaia import agent_identity

    monkeypatch.setenv("GAIA_DISPATCH_TURN", "")
    named, rest = agent_identity.split_caller(["memory", "add", "--caller", "turn-me", "--name", "x"])
    assert (named, rest) == (["turn-me"], ["memory", "add", "--name", "x"])
    agent_identity.bind_caller("turn-me")
    assert agent_identity.dispatch_turn_from_env() == "turn-me"
