"""A store behind the code degrades with the command that migrates it, never with raw SQL.

The store is the published v37 base, the schema the defect was filed from: its
approval_grants has no ``source`` column and its agent_contract_handoffs
predates the dispatch binding, so every query the current code runs there
fails on a missing column.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_GAIA = _REPO / "bin" / "gaia"
for _path in (_REPO / "bin", _REPO / "tests" / "fixtures" / "published_bases"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from cli.doctor import EXPECTED_SCHEMA_VERSION, check_schema_version  # noqa: E402
from loader import load_base  # noqa: E402

STALE = 37
CHAIN = f"gaia migrate apply --consent-chain v{STALE}..v{EXPECTED_SCHEMA_VERSION}"


@pytest.fixture
def stale_store(tmp_path, monkeypatch):
    db = tmp_path / "gaia.db"
    load_base(STALE, db)
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GAIA_DB", str(db))
    monkeypatch.delenv("GAIA_DISPATCH_AGENT", raising=False)
    return db


def _validate(command: str):
    from modules.tools.bash_validator import BashValidator

    return BashValidator()._validate_single_command(
        command, session_id="s-behind", tool_use_id="call-1", agent_type="gaia-system",
    )


def test_a_t3_on_a_store_behind_names_the_gap_and_the_migration(stale_store):
    result = _validate("git push origin main")

    assert not result.allowed
    assert f"schema v{STALE}" in result.reason and CHAIN in result.reason, result.reason
    assert "no such column" not in result.reason


@pytest.mark.parametrize("command", [CHAIN, "gaia update", "gaia install"])
def test_the_commands_that_migrate_the_store_keep_their_signature_verdict(stale_store, command):
    result = _validate(command)

    assert not result.allowed
    assert result.approval_id and result.rule == "sign.lands", (result.rule, result.reason)


def test_approving_the_migration_where_no_grant_fits_names_the_terminal_route(stale_store):
    from gaia.approvals import store

    requested = _validate(CHAIN)
    row = store.get_by_id(requested.approval_id)
    activated = store.activate_approval_atomically(
        requested.approval_id, approver_session="s-behind", agent_id=row["agent_id"],
        binding={"session_id": row["session_id"], "agent_id": row["agent_id"], "call_id": "ask-1"},
    )

    assert not activated.success
    assert CHAIN in activated.reason and "terminal outside the agent session" in activated.reason, activated.reason
    retried = _validate(CHAIN)
    assert not retried.allowed and retried.rule == "sign.lands"


def test_doctor_grades_the_store_behind_the_code_as_an_error(stale_store):
    graded = check_schema_version()

    assert graded["severity"] == "error", graded
    assert CHAIN in json.dumps(graded)


def test_finalize_names_the_gap_instead_of_raw_sql(stale_store, tmp_path):
    env = {k: v for k, v in os.environ.items()
           if k not in ("GAIA_DISPATCH_AGENT", "GAIA_WORKSPACE", "GAIA_SESSION_ID")}
    env["HOME"] = str(tmp_path / "home")

    def gaia(*argv: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(_GAIA), "contract", *argv], capture_output=True,
                              text=True, env=env, cwd=str(tmp_path), timeout=120)

    born = gaia("init", "--json")
    assert born.returncode == 0, (born.stdout, born.stderr)
    draft = json.loads(born.stdout)["draft_id"]
    for argv in (
        ("set", "--draft-id", draft, "conclusion", "nothing to close"),
        ("set", "--draft-id", draft, "agent_status.next_action", "done"),
        ("set", "--draft-id", draft, "agent_status.agent_state", "BLOCKED"),
    ):
        step = gaia(*argv)
        assert step.returncode == 0, (argv, step.stdout, step.stderr)

    closed = gaia("finalize", "--draft-id", draft)

    assert closed.returncode != 0
    assert f"schema v{STALE}" in closed.stderr and CHAIN in closed.stderr, closed.stderr
    assert "no column named" not in closed.stderr and "no such column" not in closed.stderr
