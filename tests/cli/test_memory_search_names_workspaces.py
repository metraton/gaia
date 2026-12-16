"""An empty memory search outside every registered project names the workspace it read and who else holds rows, and a kernel born with no project says so."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import copy_bootstrapped_db

_REPO_ROOT = Path(__file__).resolve().parents[2]
for _path in (_REPO_ROOT, _REPO_ROOT / "hooks"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from modules.context.kernel_builder import KERNEL_BUDGET, build_kernel_context  # noqa: E402

HEADING = "# Project context"


@pytest.fixture()
def db(tmp_path, monkeypatch, bootstrapped_db_template):
    """A store where ``launch`` holds only a missing project and ``client`` an active one with two rows about quota."""
    data = tmp_path / "data"
    db = copy_bootstrapped_db(bootstrapped_db_template, data / "gaia.db")
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GAIA_DATA_DIR", str(data))
    monkeypatch.setenv("GAIA_DB", str(db))
    for name in ("GAIA_DISPATCH_AGENT", "GAIA_DISPATCH_WORKSPACE", "GAIA_WORKSPACE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    con = sqlite3.connect(db)
    try:
        for workspace in ("launch", "client"):
            con.execute("INSERT OR IGNORE INTO workspaces (name, identity) VALUES (?, ?)", (workspace, workspace))
        con.execute(
            "INSERT INTO projects (workspace, name, path, status) VALUES ('launch', 'gone', '/work/gone', 'missing')"
        )
        con.execute(
            "INSERT INTO projects (workspace, name, path, project_identity) "
            "VALUES ('client', 'platform', '/work/platform', 'github.com/client/platform')"
        )
        con.commit()
    finally:
        con.close()
    for index in range(2):
        _memory(db, "client", f"atom_client_quota_{index}", "GPU quota measured for the client")
    return db


def _memory(db: Path, workspace: str, name: str, body: str) -> None:
    con = sqlite3.connect(db)
    try:
        con.execute(
            "INSERT INTO memory (workspace, name, type, description, body, class, updated_at) "
            "VALUES (?, ?, 'atom', ?, ?, 'anchor', '2026-12-01T00:00:00Z')",
            (workspace, name, body, body),
        )
        con.commit()
    finally:
        con.close()


def _search(db: Path, *flags: str, dispatch_workspace: str = "launch") -> subprocess.CompletedProcess:
    env = dict(os.environ, GAIA_DB=str(db), GAIA_DATA_DIR=str(db.parent), GAIA_DISPATCH_WORKSPACE=dispatch_workspace)
    result = subprocess.run(
        [sys.executable, str(_REPO_ROOT / "bin" / "gaia"), "memory", "search", "quota", *flags],
        capture_output=True, text=True, env=env, check=False,
    )
    assert result.returncode == 0, result.stderr
    return result


def _named_elsewhere(stdout: str) -> list:
    return [line for line in stdout.splitlines() if "client (2)" in line]


@pytest.mark.parametrize("scope", ["both", "memory"])
def test_an_empty_search_outside_every_registered_project_names_where_it_read_and_who_holds_rows(db, scope):
    text = _search(db, "--scope", scope)
    structured = json.loads(_search(db, "--scope", scope, "--json").stdout)

    (line,) = _named_elsewhere(text.stdout)
    assert "launch" in line and "--workspace" in line
    assert structured["searched"] == {
        "workspace": "launch",
        "other_workspaces": [{"workspace": "client", "rows": 2}],
    }


def test_a_search_with_a_match_prints_no_such_line(db):
    _memory(db, "launch", "atom_launch_quota", "quota noted at the launch folder")

    text = _search(db)
    structured = json.loads(_search(db, "--json").stdout)

    assert "atom_launch_quota" in text.stdout
    assert not _named_elsewhere(text.stdout)
    assert "searched" not in structured


def test_an_empty_search_in_a_workspace_with_a_registered_project_stays_as_it_was(db):
    text = subprocess.run(
        [sys.executable, str(_REPO_ROOT / "bin" / "gaia"), "memory", "search", "nosuchword", "--workspace", "client"],
        capture_output=True, text=True, check=False,
        env=dict(os.environ, GAIA_DB=str(db), GAIA_DATA_DIR=str(db.parent)),
    )

    assert text.returncode == 0, text.stderr
    assert "Curated (0):" in text.stdout
    assert "launch" not in text.stdout and "holds no registered project" not in text.stdout


def _row(project) -> dict:
    return {
        "contract_id": "a0123456789abcdef.beefcafe0123",
        "agent_id": "a0123456789abcdef",
        "workspace": "launch",
        "dispatch_prompt": "check the quota",
        "dispatch_project": project,
        "kernel_sections": json.dumps({"role": "primary", "surface": "live_runtime", "can_read": ["stack"]}),
    }


def test_a_kernel_born_with_no_project_says_so_in_one_line_where_the_project_context_would_be(db):
    kernel = build_kernel_context(_row(None), agent_name="cloud-troubleshooter", db_path=db)

    block = kernel.split(f"{HEADING}\n\n")[1].split("\n\n")[0]
    assert "\n" not in block
    assert "no project" in block.lower() and "launch" in block
    assert kernel.index("# Your Contract") < kernel.index(HEADING) < kernel.index("# Your CLI")
    assert len(kernel) <= KERNEL_BUDGET


def test_a_kernel_born_with_a_project_carries_no_such_line(db):
    kernel = build_kernel_context(_row("platform (/work/platform)"), agent_name="cloud-troubleshooter", db_path=db)

    assert "no project" not in kernel.lower()
