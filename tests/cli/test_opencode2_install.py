"""OpenCode 2 registration: the form Desktop's 2.6.1 server loads, the V1 cleanup, the version floor, uninstall and doctor."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO / "bin") not in sys.path:
    sys.path.insert(0, str(_REPO / "bin"))

from cli import _install_helpers, _install_state, _manifest  # noqa: E402

_LOAD_CASES = json.loads(
    (_REPO / "tests" / "opencode" / "fixtures" / "v2-2.6.1" / "run10-plugins-key.json").read_text()
)["desktop"]["cases"]


@pytest.fixture(autouse=True)
def _opencode_2(monkeypatch):
    monkeypatch.setattr(_install_helpers, "opencode_version", lambda: (2, 6, 1))


def _workspace_package(workspace: Path) -> Path:
    """The package as npm leaves it in a workspace, with the real shipped entry."""
    package = workspace / "node_modules" / "@jaguilar87" / "gaia"
    (package / "opencode").mkdir(parents=True)
    (package / "package.json").write_text('{"name": "@jaguilar87/gaia", "version": "6.0.0"}\n')
    (package / "opencode" / "index.ts").write_text((_REPO / "opencode" / "index.ts").read_text())
    (package / "opencode" / "agent-policy.json").write_text('{"default": {"mode": "subagent"}}\n')
    agent = package / "agents" / "gaia-orchestrator.md"
    agent.parent.mkdir()
    agent.write_text("---\nname: gaia-orchestrator\ndescription: Routes work\n---\nPrompt\n")
    (package / "opencode" / "agent-inventory.json").write_text(
        '{"version": 1, "agents": ["agents/gaia-orchestrator.md"]}\n'
    )
    skill = package / "skills" / "sample" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: sample\ndescription: Sample\n---\n")
    return package


def _plugin_items(config: dict) -> list[str]:
    return [*config.get("plugin", []), *config.get("plugins", [])]


def test_the_measured_load_cases_are_a_directory_loading_and_a_file_path_refused():
    loaded = {case["config"].split("[")[1].split("]")[0]: case["setup_ran"] for case in _LOAD_CASES}
    assert loaded['"<scratch>/plug-dir-probe"'] is True
    assert loaded['"<ws>/node_modules/@jaguilar87/gaia/opencode/plugin.ts"'] is False


def test_install_registers_the_package_directory_under_plugins_never_a_file(tmp_path):
    package = _workspace_package(tmp_path)

    result = _install_helpers.configure_opencode_plugin(tmp_path, package)

    assert result["action"] == "updated", result
    config = json.loads((tmp_path / "opencode.json").read_text())
    assert config["plugins"] == [str(package / "opencode")]
    assert "plugin" not in config
    assert all(Path(item).is_dir() for item in _plugin_items(config))
    assert (Path(config["plugins"][0]) / "index.ts").is_file()


def test_an_upgrade_drops_the_v1_file_path_entry_and_keeps_foreign_plugins(tmp_path):
    package = _workspace_package(tmp_path)
    v1_entry = str(package / "opencode" / "plugin.ts")
    (tmp_path / "opencode.json").write_text(json.dumps({
        "$schema": "https://opencode.ai/config.json",
        "plugin": [v1_entry, "/home/u/my-plugin"],
        "plugins": ["/old/node_modules/@jaguilar87/gaia/opencode"],
    }))

    _install_helpers.configure_opencode_plugin(tmp_path, package)

    config = json.loads((tmp_path / "opencode.json").read_text())
    assert config["plugin"] == ["/home/u/my-plugin"]
    assert config["plugins"] == [str(package / "opencode")]
    assert not any(item.endswith(".ts") for item in _plugin_items(config))


def test_a_v1_entry_alone_leaves_no_empty_plugin_key(tmp_path):
    package = _workspace_package(tmp_path)
    (tmp_path / "opencode.json").write_text(json.dumps({"plugin": [str(package / "opencode" / "plugin.ts")]}))

    _install_helpers.configure_opencode_plugin(tmp_path, package)

    assert "plugin" not in json.loads((tmp_path / "opencode.json").read_text())


def test_an_opencode_older_than_2_is_refused_naming_opencode_2(tmp_path, monkeypatch):
    package = _workspace_package(tmp_path)
    monkeypatch.setattr(_install_helpers, "opencode_version", lambda: (1, 18, 32))

    result = _install_helpers.configure_opencode_plugin(tmp_path, package)

    assert result["action"] == "error"
    assert "OpenCode 1.18.32" in result["details"] and "OpenCode 2" in result["details"]
    assert not (tmp_path / "opencode.json").exists()


def test_an_entry_without_the_v2_default_is_refused(tmp_path):
    package = _workspace_package(tmp_path)
    (package / "opencode" / "index.ts").write_text(
        'export const GaiaOpenCodePlugin = async () => ({})\nexport default { id: "gaia", server: GaiaOpenCodePlugin }\n'
    )

    result = _install_helpers.configure_opencode_plugin(tmp_path, package)

    assert result["action"] == "error" and "setup" in result["details"]


def test_uninstall_takes_the_directory_registration_back(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia-data"))
    workspace = tmp_path / "ws"
    package = _workspace_package(workspace)
    (workspace / "opencode.json").write_text(json.dumps({"plugin": ["/home/u/my-plugin"]}))
    _install_helpers.configure_opencode_plugin(workspace, package)

    _manifest.uninstall(workspace, channel=_manifest.OPENCODE_CHANNEL, package_manager_owns_package=True)

    assert json.loads((workspace / "opencode.json").read_text()) == {"plugin": ["/home/u/my-plugin"]}


def _machine(workspace: Path, home: Path) -> _install_state.Machine:
    return _install_state.Machine(
        workspace=workspace, user_settings=home / ".claude" / "settings.json",
        plugins_dir=home / ".claude" / "plugins", opencode_global=home / ".config" / "opencode",
        npm_prefix=None, path_gaia=None, plugin_root=None, windows=False, db_path=home / ".gaia" / "gaia.db")


@pytest.mark.parametrize("entry, file_path_reported", [("opencode/plugin.ts", True), ("opencode", False)])
def test_doctor_reports_a_file_path_registration_and_accepts_the_directory(tmp_path, entry, file_path_reported):
    package = _workspace_package(tmp_path)
    (package / "opencode" / "plugin.ts").write_text("export {}\n")
    (tmp_path / "opencode.json").write_text(json.dumps({"plugins": [str(package / entry)]}))
    findings: list = []

    channel = _install_state._opencode(_machine(tmp_path, tmp_path / "home"), [], findings)

    assert channel["entries"][0]["root"] == str(package)
    reported = [f for f in findings if "file path" in f["detail"]]
    assert bool(reported) is file_path_reported
