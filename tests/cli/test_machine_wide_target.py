"""Gaia refuses to install into a folder whose registration would reach every folder of the machine."""

import argparse
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "bin"), str(_ROOT / "hooks"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from cli import dev as dev_mod  # noqa: E402
from cli import install as install_mod  # noqa: E402
from gaia.install_root import machine_wide_target  # noqa: E402
from modules.core import plugin_setup  # noqa: E402
from modules.core.paths import clear_path_cache  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch, _isolate_gaia_data_dir):
    home = tmp_path / "home"
    (home / "ws").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    for var in ("XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "CLAUDE_PLUGIN_ROOT", "INIT_CWD"):
        monkeypatch.delenv(var, raising=False)
    return home


@pytest.mark.parametrize("target", ["", "..", ".claude", ".claude/projects", ".config/opencode", ".codex/skills"])
def test_the_home_folder_its_ancestors_and_host_user_config_are_refused(home, target):
    path = (home / target).resolve()
    assert machine_wide_target(path) is not None


def test_a_folder_inside_home_is_an_install_folder(home):
    assert machine_wide_target(home / "ws") is None


def test_install_refuses_home_before_taking_the_lock(home, capsys):
    args = argparse.Namespace(workspace=str(home), db_path=None, skip_workspace=False, postinstall=False)

    code = install_mod.install_channels(args, ("npm",))

    assert code == 1
    assert "every folder" in capsys.readouterr().err
    assert not (home / ".claude").exists()


def test_dev_refuses_home(home, capsys):
    args = argparse.Namespace(workspace=str(home), channel="plugin", host=None)

    assert dev_mod.cmd_dev(args) == 1
    assert "every folder" in capsys.readouterr().err


def test_a_session_opened_in_home_writes_nothing(home, monkeypatch):
    monkeypatch.chdir(home)
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(home / "cache" / "gaia" / "5.9.1"))
    monkeypatch.delenv("CLAUDE_PLUGIN_DATA", raising=False)
    clear_path_cache()
    try:
        assert plugin_setup.run_first_time_setup() is None
    finally:
        clear_path_cache()
    assert not (home / ".claude").exists()


def test_a_workspace_recorded_at_home_never_draws_first_time_setup_into_claude_code_user_folder(home, monkeypatch):
    from gaia import install_root

    project = home / "ws" / "proj"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(home / "cache" / "gaia" / "5.9.1"))
    monkeypatch.delenv("CLAUDE_PLUGIN_DATA", raising=False)
    monkeypatch.setattr(install_root, "registered_roots", lambda database=None: {home.resolve(): "home"})
    clear_path_cache()
    try:
        plugin_setup.run_first_time_setup()
    finally:
        clear_path_cache()
    assert not (home / ".claude" / "settings.local.json").exists()
    assert install_root.installed_root(project) == project.resolve()


@pytest.mark.parametrize("start", ["", ".claude/plugins", ".config/opencode", ".codex"])
def test_installed_root_never_yields_home_or_a_host_user_folder(home, start):
    from gaia.install_root import MachineWideFolder, installed_root

    with pytest.raises(MachineWideFolder):
        installed_root(home / start)
