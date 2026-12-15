"""Under a host session a gaia write naming no caller does not run; `gaia paths` is the write, seen on disk."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import copy_bootstrapped_db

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


def test_the_named_caller_is_the_turn_every_reader_sees(monkeypatch):
    from gaia import agent_identity

    monkeypatch.setenv("GAIA_DISPATCH_TURN", "")
    named, rest = agent_identity.split_caller(["memory", "add", "--caller", "turn-me", "--name", "x"])
    assert (named, rest) == (["turn-me"], ["memory", "add", "--name", "x"])
    agent_identity.bind_caller("turn-me")
    assert agent_identity.dispatch_turn_from_env() == "turn-me"
