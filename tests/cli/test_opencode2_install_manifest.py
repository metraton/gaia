"""The install manifest records the opencode.json keys `--channel opencode` writes, and the session's integrity notice names their drift."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
for path in (REPO / "bin", REPO / "hooks"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from cli import _install_helpers, _manifest  # noqa: E402
from modules.session.install_integrity import integrity_notice  # noqa: E402

from tests.cli.test_opencode2_install import _workspace_package  # noqa: E402


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """A workspace whose own opencode.json had a user plugin and a user agent, then `--channel opencode` wired it."""
    monkeypatch.setattr(_install_helpers, "opencode_version", lambda: (2, 6, 1))
    workspace = tmp_path / "ws"
    package = _workspace_package(workspace)
    (workspace / ".claude").mkdir()
    (workspace / "opencode.json").write_text(json.dumps({"plugins": ["/home/u/mine"], "agent": {"mine": {"mode": "primary"}}}))
    baseline, _ = _manifest.baseline_for(workspace)
    assert _install_helpers.configure_opencode_plugin(workspace, package)["action"] == "updated"
    _manifest.record(workspace, baseline, channel=_manifest.OPENCODE_CHANNEL, version="test",
                     package_channels=[_manifest.OPENCODE_CHANNEL])
    return workspace, package


def _ops(workspace: Path) -> "list[dict]":
    entry = next(e for e in _manifest.load(workspace)["entries"] if e["path"] == "opencode.json")
    return entry["json_ops"]


def test_the_manifest_records_the_plugins_entry_the_agent_map_and_default_agent(installed):
    workspace, package = installed

    ops = _ops(workspace)

    assert {"op": "list", "path": ["plugins"], "added": [str(package / "opencode")], "removed": []} in ops
    assert any(op["path"][:2] == ["agent", "gaia-orchestrator"] for op in ops)
    assert {"op": "add", "path": ["default_agent"], "value": "gaia-orchestrator"} in ops
    assert not any(op["path"][:2] == ["agent", "mine"] for op in ops)
    assert integrity_notice(workspace) == ""


@pytest.mark.parametrize("drift", [
    lambda c, pkg: c.update(plugins=["/home/u/mine"]),
    lambda c, pkg: c["agent"].pop("gaia-orchestrator"),
    lambda c, pkg: c.update(default_agent="build"),
], ids=["plugins-entry-removed", "agent-removed", "default-agent-changed"])
def test_drift_of_a_written_key_is_named_and_a_user_key_is_not(installed, drift):
    workspace, package = installed
    config_path = workspace / "opencode.json"
    config = json.loads(config_path.read_text())
    config["agent"]["mine"] = {"mode": "subagent"}
    config_path.write_text(json.dumps(config))
    assert integrity_notice(workspace) == ""

    drift(config, package)
    config_path.write_text(json.dumps(config))

    assert "opencode.json" in integrity_notice(workspace)


def test_an_install_without_claude_code_records_its_manifest_in_opencode_and_names_a_moved_skill_link(tmp_path):
    workspace = tmp_path / "ws"
    package = _workspace_package(workspace)
    baseline, _ = _manifest.baseline_for(workspace)
    _install_helpers.configure_opencode_plugin(workspace, package)
    _manifest.record(workspace, baseline, channel=_manifest.OPENCODE_CHANNEL, version="test",
                     package_channels=[_manifest.OPENCODE_CHANNEL])

    assert (workspace / ".opencode" / _manifest.MANIFEST_NAME).is_file()
    assert not (workspace / ".claude").exists()
    entry = next(e for e in _manifest.load(workspace)["entries"] if e["path"] == ".opencode/skills/sample")
    assert entry["written"]["type"] == "symlink"
    assert integrity_notice(workspace) == ""

    link = workspace / ".opencode" / "skills" / "sample"

    link.unlink()
    link.symlink_to(tmp_path)

    assert ".opencode/skills/sample" in integrity_notice(workspace)
