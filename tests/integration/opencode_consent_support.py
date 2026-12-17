"""Shared setup for the OpenCode consent tests: an isolated workspace and store, and the real request producer."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOKS_DIR = REPO_ROOT / "hooks"
for _path in (str(REPO_ROOT), str(HOOKS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

GAIA_CLI = REPO_ROOT / "bin" / "gaia"

ROOT_SESSION_ID = "ses-t5-root"
SESSION_ID = "ses-t5-retry"
CALL_ID = "call-t5-retry"
AGENT_ID = "gaia-system"

# Two T3 commands carried only as data; the second exists so a set has an index that never runs.
FIRST_COMMAND = "git push origin main"
SECOND_COMMAND = "docker push registry/app:1"


def _isolated_env(root, bootstrapped_db_template):
    """Create a workspace whose hook files and substrate share one isolated root."""
    from tests.conftest import IsolatedRuntimeEnv, copy_bootstrapped_db

    env = IsolatedRuntimeEnv(root)
    env.prepare_hook_workspace()
    db_path = Path(env["GAIA_DB"])
    copy_bootstrapped_db(bootstrapped_db_template, db_path)
    return env, db_path


@pytest.fixture()
def db_env(tmp_path, monkeypatch, bootstrapped_db_template):
    """Use actual hook path resolution inside this test's private workspace."""
    env, db_path = _isolated_env(tmp_path / "state", bootstrapped_db_template)
    monkeypatch.chdir(env["WORKSPACE"])
    monkeypatch.setenv("GAIA_DB", str(db_path))
    monkeypatch.setenv("GAIA_DATA_DIR", env["GAIA_DATA_DIR"])
    monkeypatch.setenv("GAIA_OPENCODE_ATTESTATION_DIR", env["GAIA_OPENCODE_ATTESTATION_DIR"])
    from gaia.paths import db_path as resolved_db_path
    from gaia.store import writer
    from modules.core.paths import clear_path_cache, find_claude_dir, get_plugin_data_dir
    from modules.core.state import _get_state_dir, _get_state_file_path

    monkeypatch.delenv("CLAUDE_PLUGIN_DATA", raising=False)
    clear_path_cache()
    claude_dir = Path(env["WORKSPACE"]) / ".claude"
    assert find_claude_dir() == claude_dir
    assert get_plugin_data_dir() == claude_dir
    assert _get_state_dir().parent == claude_dir
    assert _get_state_file_path().parent == claude_dir

    assert resolved_db_path().resolve() == db_path.resolve()
    with writer._connect() as con:
        actual_path = Path(con.execute("PRAGMA database_list").fetchone()[2])
        assert actual_path.resolve() == db_path.resolve()
        assert con.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0
    return env, db_path


def _request_set(env, commands=(FIRST_COMMAND, SECOND_COMMAND), session_id=SESSION_ID):
    """Seal the set with the real plan-first producer, never by hand."""
    argv = [sys.executable, str(GAIA_CLI), "approvals", "request-set"]
    for command in commands:
        argv += ["--command", command, "--does", "Publica una parte.", "--impact", "Queda visible."]
    argv += [
        "--what", "Publicar la rama y la imagen.",
        "--question", "¿Publico la rama y la imagen?",
        "--rationale", "Publish the branch and the image under one consent",
        "--verification", "git -C . log --oneline -1",
        "--rollback", "revert the published revision",
        "--shared-state", "Sí: publica en el remoto compartido.",
        "--caller", session_id,
        "--json",
    ]
    child_shell = {"GAIA_HOST_SESSION_ID": session_id, "GAIA_DISPATCH_AGENT": AGENT_ID, "GAIA_DISPATCH_TURN": session_id}
    result = subprocess.run(argv, cwd=env["WORKSPACE"], env={**env, **child_shell},
                            capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    return json.loads(result.stdout.strip().splitlines()[-1])["approval_id"]


def _approval_status(db_path, approval_id):
    with sqlite3.connect(db_path) as con:
        return con.execute(
            "SELECT status FROM approvals WHERE id=?", (approval_id,)
        ).fetchone()[0]


def _rendered(approval_id):
    from gaia.approvals import store, surface

    return surface.render(json.loads(store.get_by_id(approval_id)["payload_json"]), approval_id)


def _shown(approval_id):
    from gaia.approvals.store import get_history

    return [
        (event["session_id"], json.loads(event["metadata_json"]))
        for event in get_history(approval_id) if event["event_type"] == "SHOWN"
    ]
