"""Every folder that installs Gaia is recorded in the data home until its uninstall, so checks run from one folder see the others."""

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
for entry in (REPO_ROOT, REPO_ROOT / "bin"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from cli import _install_state, uninstall  # noqa: E402
from gaia import install_folders  # noqa: E402


def test_recorded_folders_are_listed_until_forgotten_and_gone_ones_are_skipped(tmp_path):
    a, b, gone = tmp_path / "a", tmp_path / "b", tmp_path / "gone"
    for folder in (a, b, gone):
        folder.mkdir()
        install_folders.record(folder)
    install_folders.record(a)
    gone.rmdir()

    assert install_folders.folders() == [a.resolve(), b.resolve()]
    assert install_folders.forget(a) is True
    assert install_folders.forget(a) is False
    assert install_folders.folders() == [b.resolve()]


def test_a_record_of_another_schema_is_skipped(tmp_path):
    install_folders.record(tmp_path)
    entry = next(install_folders.registry_dir().glob("*.json"))
    entry.write_text(f'{{"schema": 2, "folder": "{tmp_path.resolve()}"}}', encoding="utf-8")

    assert install_folders.folders() == []


def test_the_machine_reads_the_recorded_folders(tmp_path):
    install_folders.record(tmp_path)

    machine = _install_state.Machine.current(tmp_path, tmp_path / "settings.json", tmp_path / "plugins")

    assert machine.install_folders == (tmp_path.resolve(),)


def test_a_plugin_session_records_its_install_folder(tmp_path, monkeypatch):
    sys.path.insert(0, str(REPO_ROOT / "hooks"))
    from contextlib import nullcontext

    from modules.core import plugin_setup

    monkeypatch.setattr("gaia.install_root.installed_root", lambda *_a: tmp_path)
    monkeypatch.setattr(plugin_setup, "recorded_in_manifest", nullcontext)
    for step in ("ensure_plugin_registry", "setup_project_permissions", "_sync_workspace_hooks"):
        monkeypatch.setattr(plugin_setup, step, lambda: False)

    plugin_setup.run_first_time_setup()

    assert install_folders.folders() == [tmp_path.resolve()]


def test_uninstall_forgets_the_folder_and_a_dry_run_keeps_it(tmp_path):
    install_folders.record(tmp_path)
    args = argparse.Namespace(workspace=str(tmp_path), quiet=True, no_backup=True, json=False,
                              db_path=str(tmp_path / "gaia.db"), snapshot_dir=str(tmp_path / "snap"), channel=None)

    uninstall.cmd_uninstall(argparse.Namespace(**{**vars(args), "dry_run": True}))
    kept = install_folders.folders()
    uninstall.cmd_uninstall(argparse.Namespace(**{**vars(args), "dry_run": False}))

    assert kept == [tmp_path.resolve()]
    assert install_folders.folders() == []
