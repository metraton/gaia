"""Every Gaia writer of Claude Code settings writes the folder's settings.local.json, never the project's or the user's settings.json."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (_REPO_ROOT, _REPO_ROOT / "hooks", _REPO_ROOT / "bin"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from cli import _dev_plugin, _install_state, doctor, install  # noqa: E402
from modules.core import paths, plugin_setup  # noqa: E402

_NPM_PACKAGE = "@jaguilar87/gaia"
_USER_DOC = {"env": {"USER_VAR": "keep"}}


@pytest.fixture()
def machine(tmp_path, monkeypatch):
    home, workspace = tmp_path / "home", tmp_path / "ws"
    home.mkdir()
    package = workspace / "node_modules" / _NPM_PACKAGE
    (package / "bin").mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({"name": _NPM_PACKAGE, "version": "5.9.1"}))
    (workspace / "package.json").write_text(json.dumps({"dependencies": {_NPM_PACKAGE: "5.9.1"}}))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GAIA_DB", str(tmp_path / "data" / "gaia.db"))
    for key in ("CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA", "INIT_CWD", "CLAUDE_PROJECT_DIR",
                "GAIA_WORKSPACE", "GAIA_DISPATCH_WORKSPACE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(workspace)
    paths.clear_path_cache()
    yield workspace, home
    paths.clear_path_cache()


def _run_every_writer(workspace: Path) -> None:
    quiet = {"action": "noop", "details": ""}
    with patch.object(install, "_run_bootstrap", return_value={"rc": 0, "detail": ""}), \
         patch.object(install, "_seed_contract_permissions", return_value=quiet), \
         patch.object(install, "_seed_surface_routing", return_value=quiet), \
         patch.object(install, "_workspace_status", return_value=quiet):
        assert install.cmd_install(argparse.Namespace(
            postinstall=False, quiet=True, verbose=False, db_path=None, workspace=str(workspace),
            host="claude_code", skip_workspace=False, strict_wiring=False)) == 0
    plugin_setup.run_first_time_setup()
    doctor._apply_agent_fix(workspace)
    assert _dev_plugin.select_dev_plugin(workspace)["action"] != "error"
    _dev_plugin.deselect_dev_plugin(workspace)


@pytest.mark.parametrize("user_files", [False, True], ids=["absent", "present"])
def test_no_writer_touches_project_or_user_settings(machine, user_files):
    workspace, home = machine
    shared = [workspace / ".claude" / "settings.json", home / ".claude" / "settings.json"]
    if user_files:
        for path in shared:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(_USER_DOC))
    before = {path: path.read_bytes() if path.exists() else None for path in shared}

    _run_every_writer(workspace)

    assert {path: path.read_bytes() if path.exists() else None for path in shared} == before
    local = json.loads((workspace / ".claude" / "settings.local.json").read_text())
    assert local["agent"] == "gaia-orchestrator"
    assert "Bash(*)" in local["permissions"]["allow"]
    assert local["attribution"] == plugin_setup.HIDDEN_ATTRIBUTION


def test_doctor_target_moves_a_project_scope_plugin_into_the_folders_local_scope(tmp_path):
    key, ws = "gaia@gaia-marketplace", str(tmp_path)
    project_settings = str(tmp_path / ".claude" / "settings.json")
    source = {"source": "github", "repo": "metraton/gaia", "ref": "v5.9.0"}
    channel = {
        "key": key, "marketplace": "gaia-marketplace", "directory": False,
        "declared": {"scope": "project", "file": project_settings, "source": source},
        "registered": {"source": source, "location": str(tmp_path / "clone")},
        "installed": [{"scope": "project", "project": ws, "serves_workspace": True, "version": "5.9.0",
                       "exists": True, "orphaned": False}],
        "enabled": {"value": True, "scope": "project", "file": project_settings},
        "user_enabled": None, "user_declared": None,
    }
    steps: list = []

    _install_state._plugin_steps(channel, "5.9.1", "v5.9.1", ws, steps)

    commands = [step["command"] for step in steps if step["command"]]
    writes = [c for c in commands if c.split()[2] in ("add", "install", "enable", "update")]
    assert writes and all(c.endswith("--scope local") for c in writes), commands
    assert f"claude plugin uninstall {key} --scope project" in commands
    assert f"claude plugin disable {key} --scope project" in commands
    assert any(step["kind"] == "edit" and step["file"] == project_settings for step in steps)
